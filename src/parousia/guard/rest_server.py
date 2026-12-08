"""REST ingest server — FastAPI endpoint for Postfix pipe handoff.

Accepts parsed email JSON, enforces rate limits, and forwards to agent webhook.
"""

import asyncio
import json
import logging
import os
import time
import uuid
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from parousia.config import load_config
from parousia.auth.accounts import AccountStore
from parousia.auth.invites import InviteStore
from parousia.auth.middleware import AgentAuthMiddleware, get_account
from parousia.auth.onboard import OnboardRequest, OnboardResponse, handle_onboard
from parousia.inbox.inbox_store import InboxStore

logger = logging.getLogger("parousia.rest")

app = FastAPI(title="Parousia Guard — REST Ingress")

# ── Stores ──────────────────────────────────────

_account_store = AccountStore()
_invite_store = InviteStore()
_inbox_store = InboxStore()


@app.on_event("startup")
async def startup_accounts():
    _account_store.connect()
    _invite_store.connect()
    # Initialize inbox store
    global _inbox_store
    _inbox_store = InboxStore()


app.add_middleware(
    AgentAuthMiddleware,
    account_store=_account_store,
    public_paths={
        "/health", "/onboard", "/docs", "/openapi.json",
        "/ingest", "/approval/pending", "/metrics", "/dashboard",
        "/admin",  # Admin endpoints have their own auth (PAROUSIA_ADMIN_KEY)
    },
)


class IngestRequest(BaseModel):
    sender: str = Field(..., description="From address of the email")
    recipient: str = Field(..., description="To address (agent@domain)")
    subject: str = Field(default="", description="Email subject line")
    body: str = Field(default="", description="Plain-text email body")
    agent_id: str = Field(..., description="Agent identifier (local part of recipient)")
    raw_mime: str = Field(default="", description="Raw RFC 822 message")
    dkim_verified: bool = Field(default=False)
    spf_verified: bool = Field(default=False)
    timestamp: Optional[str] = Field(default=None)


class IngestResponse(BaseModel):
    status: str = "accepted"
    agent_id: str
    task_id: str


def _ingest_calendar(raw_mime: str, agent_id: str) -> dict:
    """Extract `text/calendar` and `.ics` parts from an inbound RFC 822 message
    and ingest them into the temporal store.

    Never raises — a calendar part that fails to parse must not block the
    message itself. Returns {"event_ids": [...], "errors": [...]}.
    """
    result: dict = {"event_ids": [], "errors": []}
    if not raw_mime:
        return result
    try:
        import email
        from email import policy as _email_policy

        from parousia.temporal.db import TemporalDB
        from parousia.temporal.ingest import TemporalIngest

        msg = email.message_from_string(raw_mime, policy=_email_policy.default)
        tdb = TemporalDB()
        tdb.connect()
        tdb.create_tables()
        ti = TemporalIngest(tdb)
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition", ""))
            fname = ""
            if "filename=" in disp:
                fname = disp.split("filename=")[-1].strip('"').strip("'")
            if ctype == "text/calendar" or fname.endswith(".ics"):
                payload_bytes = part.get_payload(decode=True)
                if payload_bytes:
                    ics_text = payload_bytes.decode("utf-8", errors="replace")
                    res = ti.parse_ics(ics_text, agent_id)
                    result["event_ids"].extend(res.get("event_ids", []))
                    result["errors"].extend(res.get("errors", []))
    except Exception as e:  # noqa: BLE001 — ingest must stay resilient
        result["errors"].append(str(e))
    return result


def _extract_html(raw_mime: str) -> str | None:
    """Return the decoded payload of the first `text/html` part in an inbound
    RFC 822 message, or None when there is none.

    Same pattern as `_ingest_calendar`, one MIME type over: walk the message
    for a `text/html` part. Never raises — a parse failure yields None (the
    message still stores its text body; HTML is enrichment, not a gate).
    """
    if not raw_mime:
        return None
    try:
        import email
        from email import policy as _email_policy

        msg = email.message_from_string(raw_mime, policy=_email_policy.default)
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                payload_bytes = part.get_payload(decode=True)
                if payload_bytes:
                    return payload_bytes.decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001 — ingest must stay resilient
        logger.warning("html body extraction failed", extra={"error": str(e)})
    return None


class _TextExtractor:
    """Collect the text nodes of an HTML document (stdlib html.parser)."""

    def __init__(self) -> None:
        from html.parser import HTMLParser

        class _Parser(HTMLParser):
            _skip = ("script", "style", "noscript")

            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.parts: list[str] = []
                self._depth = 0

            def handle_starttag(self, tag, attrs):
                if tag in self._skip:
                    self._depth += 1
                elif tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"):
                    self.parts.append("\n")

            def handle_endtag(self, tag):
                if tag in self._skip and self._depth:
                    self._depth -= 1

            def handle_data(self, data):
                if not self._depth:
                    self.parts.append(data)

        self._parser = _Parser()

    def extract(self, html_text: str) -> str:
        self._parser.feed(html_text)
        text = "".join(self._parser.parts)
        # Collapse the runs of blank lines tag boundaries leave behind.
        lines = [ln.strip() for ln in text.splitlines()]
        kept: list[str] = []
        for ln in lines:
            if ln or (kept and kept[-1]):
                kept.append(ln)
        return "\n".join(kept).strip()


def _html_to_text(html_text: str) -> str:
    """Derive readable text from an HTML body: tag-stripped, script/style
    bodies dropped, whitespace normalized. Used only when the message has
    no text/plain part of its own."""
    return _TextExtractor().extract(html_text)


@app.get("/health")
async def health():
    """Health check — returns server and Redis status."""
    try:
        import redis as redis_lib

        r = redis_lib.Redis(host="localhost", port=6379, db=0, socket_connect_timeout=2)
        r.ping()
        redis_ok = True
    except Exception:
        redis_ok = False

    return JSONResponse({
        "status": "ok",
        "redis": redis_ok,
        "postfix": True,  # assumed running if this server is up
    })


@app.post("/ingest", response_model=IngestResponse)
async def ingest(request: IngestRequest):
    """Accept parsed email, route to agent webhook.

    Called by the Postfix pipe script (parousia-guard ingest).
    Must return within 2 seconds so Postfix doesn't timeout.
    """
    config = load_config()

    # Resolve agent identity against the SINGLE registry (MP-7):
    # _account_store — SQLite AccountStore. The legacy YAML agents block
    # is gone; an agent not known to AccountStore is unknown, full stop.
    agent_account = _account_store.get_account(request.agent_id)

    if agent_account is None:
        # Not in AccountStore → unknown agent (the existing 404).
        raise HTTPException(
            status_code=404, detail=f"Unknown agent: {request.agent_id}"
        )
    if agent_account.status != "active":
        # Known to AccountStore — enforce status.
        raise HTTPException(
            status_code=403,
            detail=f"Account '{request.agent_id}' is {agent_account.status}",
        )

    task_id = str(uuid.uuid4())[:12]

    # HTML enrichment: pull any text/html part out of raw_mime (same pattern
    # as the .ics walk below). When the message has no text/plain body of
    # its own, derive body_text by stripping the HTML — an HTML-only
    # confirmation mail must not store an empty body and lose its links.
    body_html = _extract_html(request.raw_mime)
    body_text = request.body
    if body_html is not None and not body_text:
        try:
            body_text = _html_to_text(body_html)
        except Exception as e:  # noqa: BLE001 — never bounce on HTML
            logger.warning(
                "html-to-text derivation failed",
                extra={"agent_id": request.agent_id, "error": str(e)},
            )

    # Create inbox message
    from parousia.inbox.inbox_store import InboxMessage
    inbox_message = InboxMessage(
        id=str(uuid.uuid4()),
        agent_id=request.agent_id,
        sender=request.sender,
        recipient=request.recipient,
        subject=request.subject,
        body_text=body_text,
        body_html=body_html,
        received_at=datetime.utcnow().isoformat() + 'Z',
        read=False,
        archived=False
    )
    
    # Store message in inbox
    message_id = _inbox_store.store_message(inbox_message)

    # Inbound calendar invite → temporal events (the .ics ingest path).
    # The pipe hands us the full RFC 822 in raw_mime; feed any text/calendar
    # or .ics part to the temporal store. Failures are logged, never bounced.
    cal = _ingest_calendar(request.raw_mime, request.agent_id)
    if cal["event_ids"]:
        logger.info(
            "inbound calendar ingested",
            extra={"agent_id": request.agent_id, "events": len(cal["event_ids"])},
        )
    if cal["errors"]:
        logger.warning(
            "inbound calendar ingest error",
            extra={"agent_id": request.agent_id, "errors": cal["errors"]},
        )

    logger.info(
        "ingest accepted",
        extra={
            "agent_id": request.agent_id,
            "task_id": task_id,
            "sender": request.sender,
            "subject": request.subject[:100],
        },
    )

    # Return the inbox message ID in the response
    return IngestResponse(agent_id=request.agent_id, task_id=message_id)


# ── Approval endpoints ──────────────────────────

@app.get("/approval/pending")
async def list_pending():
    """List all emails pending human approval."""
    config = load_config()
    import redis as redis_lib
    from parousia.guard.approval_queue import ApprovalQueue

    r = redis_lib.Redis(
        host=config.redis.host, port=config.redis.port,
        db=config.redis.db, socket_connect_timeout=2,
    )
    q = ApprovalQueue(r)
    return JSONResponse({"pending": q.list_pending()})


@app.post("/approval/{approval_id}/approve")
async def approve_email(approval_id: str):
    """Approve a pending email and send it."""
    config = load_config()
    import redis as redis_lib
    from parousia.guard.approval_queue import ApprovalQueue
    from parousia.guard.email_sender import send_email as _smtp_send

    r = redis_lib.Redis(
        host=config.redis.host, port=config.redis.port,
        db=config.redis.db, socket_connect_timeout=2,
    )
    q = ApprovalQueue(r)
    item = q.approve(approval_id)
    if not item:
        raise HTTPException(status_code=404, detail="Not found or already processed")

    try:
        msg_id = _smtp_send(
            to=item["to"], subject=item["subject"], body=item["body"],
            from_addr=item["from_addr"], reply_to=item.get("reply_to"),
        )
        return JSONResponse({"sent": True, "message_id": msg_id, "approval_id": approval_id})
    except Exception as e:
        return JSONResponse(
            {"sent": False, "error": str(e), "approval_id": approval_id},
            status_code=500,
        )


@app.post("/approval/{approval_id}/reject")
async def reject_email(approval_id: str, reason: str = ""):
    """Reject a pending email."""
    config = load_config()
    import redis as redis_lib
    from parousia.guard.approval_queue import ApprovalQueue

    r = redis_lib.Redis(
        host=config.redis.host, port=config.redis.port,
        db=config.redis.db, socket_connect_timeout=2,
    )
    q = ApprovalQueue(r)
    item = q.reject(approval_id, reason)
    if not item:
        raise HTTPException(status_code=404, detail="Not found or already processed")
    return JSONResponse({"rejected": True, "approval_id": approval_id})


# ── Monitoring endpoints ───────────────────────

@app.get("/metrics")
async def metrics():
    """Return health metrics as JSON."""
    config = load_config()
    import redis as redis_lib
    from parousia.monitoring.dashboard import collect_metrics

    r = redis_lib.Redis(
        host=config.redis.host, port=config.redis.port,
        db=config.redis.db, socket_connect_timeout=2,
    )
    # MP-7: the per-agent rate counters iterate the AccountStore registry.
    return JSONResponse(collect_metrics(config, r, account_store=_account_store))


@app.get("/dashboard")
async def dashboard():
    """Serve the monitoring dashboard HTML page."""
    from fastapi.responses import HTMLResponse

    html = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Parousia — Monitoring</title>
<style>
  :root { color-scheme: dark; }
  body { font-family: system-ui; background: #111; color: #eee; margin: 2rem; }
  .card { background: #1a1a1a; border-radius: 8px; padding: 1.5rem; margin-bottom: 1rem; border: 1px solid #333; }
  .ok { color: #4ade80; } .warn { color: #fbbf24; } .error { color: #f87171; }
  h1 { margin-top: 0; }
  pre { white-space: pre-wrap; font-size: 0.85em; }
</style>
</head>
<body>
<h1>Parousia Monitoring</h1>
<p>Auto-refreshing every 5 seconds via <a href="/metrics" style="color:#60a5fa;">/metrics</a></p>
<pre id="data">Loading...</pre>
<script>
async function refresh() {
  try {
    const r = await fetch('/metrics');
    const d = await r.json();
    document.getElementById('data').textContent = JSON.stringify(d, null, 2);
  } catch(e) {
    document.getElementById('data').textContent = 'Error: ' + e.message;
  }
}
refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>"""
    return HTMLResponse(html)


# ── Onboarding & Account endpoints ──────────────────


@app.post("/onboard", response_model=OnboardResponse)
async def onboard(request: OnboardRequest):
    return handle_onboard(_account_store, _invite_store, request)


@app.get("/account")
async def account_info(request: Request):
    account = get_account(request)
    return {
        "account_id": account.account_id,
        "display_name": account.display_name,
        "tier": account.tier,
        "status": account.status,
        "email": account.email,
        "email_verified": account.email_verified,
        "rate_limit_per_hour": account.rate_limit_per_hour,
        "browser_max_instances": account.browser_max_instances,
        "created_at": account.created_at,
    }


@app.post("/account/rotate-key")
async def rotate_key(request: Request):
    account = get_account(request)
    new_key = _account_store.rotate_key(account.account_id)
    if not new_key:
        raise HTTPException(status_code=500, detail="Key rotation failed")
    return {
        "account_id": account.account_id,
        "new_api_key": new_key,
        "message": "Key rotated! Save this new key — it will not be shown again.",
    }


# ── Inbox endpoints ───────────────────────

@app.get("/inbox")
async def list_inbox(agent_id: str, limit: int = 50, offset: int = 0, unread_only: bool = False):
    """List inbox messages for an agent."""
    messages = _inbox_store.list_messages(agent_id, limit, offset, unread_only)
    return [msg.dict() for msg in messages]


@app.get("/inbox/{message_id}")
async def get_inbox_message(message_id: str):
    """Get a specific inbox message."""
    message = _inbox_store.get_message(message_id)
    if not message:
        raise HTTPException(status_code=404, detail="Message not found")
    return message.dict()


# ── Admin endpoints (Story E) ──────────────

_ADMIN_API_KEY = os.environ.get("PAROUSIA_ADMIN_KEY", "")


def _require_admin(request: Request) -> None:
    """Raise 403 if request doesn't carry the admin API key."""
    if not _ADMIN_API_KEY:
        raise HTTPException(status_code=501, detail="Admin API not configured (set PAROUSIA_ADMIN_KEY)")
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or auth[7:] != _ADMIN_API_KEY:
        raise HTTPException(status_code=403, detail="Admin access required")


@app.post("/admin/accounts")
async def admin_create_account(request: Request):
    """Create a paid account. Requires admin API key."""
    _require_admin(request)
    body = await request.json()
    account, api_key = _account_store.create_account(
        account_id=body["account_id"],
        tier=body.get("tier", "paid"),
        email=body.get("email", ""),
        display_name=body.get("display_name", ""),
    )
    return {
        "account_id": account.account_id,
        "api_key": api_key,
        "tier": account.tier,
        "message": "Account created! Save the API key — it will not be shown again.",
    }


@app.post("/admin/accounts/{account_id}/suspend")
async def admin_suspend(account_id: str, request: Request):
    """Suspend an account. Requires admin API key."""
    _require_admin(request)
    ok = _account_store.set_status(account_id, "suspended")
    if not ok:
        raise HTTPException(status_code=404, detail="Account not found")
    return {"account_id": account_id, "status": "suspended"}


@app.post("/admin/accounts/{account_id}/reactivate")
async def admin_reactivate(account_id: str, request: Request):
    """Reactivate a suspended account. Requires admin API key."""
    _require_admin(request)
    ok = _account_store.set_status(account_id, "active")
    if not ok:
        raise HTTPException(status_code=404, detail="Account not found")
    return {"account_id": account_id, "status": "active"}