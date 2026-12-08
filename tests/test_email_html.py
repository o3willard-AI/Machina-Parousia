"""MP-50b (issue #50): send_email's optional `html_body`.

The [DONE] gate for this slice:
- `html_body` -> multipart/alternative carrying BOTH text/plain and text/html;
- the text/html part is `sanitize_html(html_body)` — script / on* handlers /
  `javascript:` URLs do not survive;
- omitting `html_body` yields single-part text/plain, byte-for-byte the message
  this module produced before the slice;
- `html_body` + `ics` -> well-formed multipart, no part dropped;
- no new dependency (stdlib only).

Mutation checks (the production deletion that reddens each test below):
* drop the `if sanitized_html: msg.attach(...)` line -> both-parts, sanitised,
  ics-composition and end-to-end tests fail;
* assign `sanitized_html = html_body` (skip the sanitizer) -> the sanitised test
  fails (script/onclick survive);
* gate the calendar part on `not sanitized_html` -> the ics test fails (calendar
  dropped, "no part dropped" broken);
* ignore `html_body` in `if ics or sanitized_html:` -> the both-parts test fails;
* attach the HTML as subtype "plain" -> the both-parts test fails;
* let html_body reach a header -> the header-injection test fails;
* fall back to the raw HTML when the sanitizer raises -> the fail-closed test
  fails (it asserts nothing is sent at all).
"""

import asyncio
import json
from email import message_from_string
from unittest.mock import MagicMock, patch

import pytest

from parousia.config import ParousiaConfig
from parousia.guard import email_sender
from parousia.guard.email_sender import send_email
from parousia.guard.html_sanitizer import sanitize_html

HTML_BODY = (
    "<html><body>"
    "<h1>Deploy window</h1>"
    "<table><tr><th>Slot</th><th>Commit</th></tr>"
    "<tr><td>15:00</td><td>abc123</td></tr></table>"
    '<p>See the <a href="https://example.com/runbook">runbook</a>.</p>'
    "</body></html>"
)

# Captured from the PRE-slice module (`git show HEAD:src/parousia/guard/
# email_sender.py`) with the clock and Message-ID frozen — the no-html_body
# message must stay byte-for-byte identical, not merely "structurally similar".
FROZEN_DATE = "Thu, 01 Jan 2026 00:00:00 +0000"
FROZEN_MSGID = "<fixed-id@example.com>"
GOLDEN_PLAIN_MESSAGE = "\n".join([
    'Content-Type: text/plain; charset="utf-8"',
    "MIME-Version: 1.0",
    "Content-Transfer-Encoding: base64",
    "From: hermes@agents.test.com",
    "To: human@example.com",
    "Subject: Deploy window",
    f"Date: {FROZEN_DATE}",
    f"Message-ID: {FROZEN_MSGID}",
    "",
    "UGxlYXNlIHJldmlldyB0aGUgdGFibGUu",
    "",
])


@pytest.fixture
def frozen_headers(monkeypatch):
    """Freeze Date and Message-ID so a raw message is deterministic."""

    class _Clock:
        @staticmethod
        def time():
            return 1767225600.0

    monkeypatch.setattr(email_sender, "formatdate", lambda timeval=None, localtime=False: FROZEN_DATE)
    monkeypatch.setattr(email_sender, "make_msgid", lambda domain=None: FROZEN_MSGID)
    monkeypatch.setattr(email_sender, "time", _Clock)


def _capture_sendmail():
    """Patch smtplib.SMTP; return (patcher, captured list)."""
    captured = []

    class _Capture:
        def __init__(self):
            self.sendmail = MagicMock(side_effect=self._sendmail)

        def _sendmail(self, from_addr, to_addrs, msg_data, **kw):
            captured.append({"from_addr": from_addr, "to_addrs": to_addrs, "data": msg_data})
            return {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    return patch("smtplib.SMTP", return_value=_Capture()), captured


def _send(**kw):
    """send_email under a captured SMTP -> (raw string, parsed Message)."""
    patcher, captured = _capture_sendmail()
    with patcher:
        send_email(**kw)
    assert captured, "sendmail was not called"
    raw = captured[0]["data"]
    return raw, message_from_string(raw)


def _leaf_parts(msg):
    return [p for p in msg.walk() if not p.is_multipart()]


def _types_in_order(msg):
    return [p.get_content_type() for p in _leaf_parts(msg)]


def _part_text(msg, content_type):
    part = next(p for p in msg.walk() if p.get_content_type() == content_type)
    return part.get_payload(decode=True).decode("utf-8")


def _base_kwargs(**overrides):
    kwargs = {
        "to": "human@example.com",
        "subject": "Deploy window",
        "body": "Please review the table.",
        "from_addr": "hermes@agents.test.com",
    }
    kwargs.update(overrides)
    return kwargs


# ── 1. The plain path must not move ───────────────────────────────────


def test_no_html_body_is_byte_for_byte_the_pre_slice_message(frozen_headers):
    """`html_body` omitted -> single-part text/plain, exactly as before.

    Byte-for-byte, not "structurally similar": the expected string was captured
    from the pre-slice module with Date/Message-ID frozen.
    """
    raw, msg = _send(**_base_kwargs())

    assert raw == GOLDEN_PLAIN_MESSAGE
    assert msg.get_content_type() == "text/plain"
    assert not msg.is_multipart()
    assert msg.get_payload(decode=True).decode("utf-8") == "Please review the table."
    assert "multipart" not in raw and "text/html" not in raw


def test_empty_html_body_is_treated_as_absent(frozen_headers):
    """An empty string means "no HTML" — there is no alternative to send."""
    raw, msg = _send(**_base_kwargs(html_body=""))

    assert raw == GOLDEN_PLAIN_MESSAGE
    assert msg.get_content_type() == "text/plain"


# ── 2. html_body -> multipart/alternative ─────────────────────────────


def test_html_body_yields_multipart_alternative_with_both_parts():
    _, msg = _send(**_base_kwargs(html_body=HTML_BODY))

    assert msg.get_content_type() == "multipart/alternative"
    # Both representations, plain first (the fallback), HTML last (preferred).
    assert _types_in_order(msg) == ["text/plain", "text/html"]
    assert _part_text(msg, "text/plain") == "Please review the table."
    html = _part_text(msg, "text/html")
    assert "<h1>Deploy window</h1>" in html
    assert "<table>" in html
    assert "runbook" in html

    part = next(p for p in msg.walk() if p.get_content_type() == "text/html")
    assert part.get_content_charset() == "utf-8"


# ── 3. The HTML is sanitised before it becomes a part ─────────────────


def test_html_is_sanitised_before_it_becomes_a_part():
    """The sent HTML is exactly `sanitize_html(html_body)`."""
    hostile = (
        "<h1>Agenda</h1>"
        '<script>alert(1)</script>'
        '<img src="x" onerror="alert(2)">'
        '<a href="javascript:alert(3)">click</a>'
        "<style>body{display:none}</style>"
        "<iframe src='https://evil.example.com'></iframe>"
        "<p>Real content survives.</p>"
    )
    _, msg = _send(**_base_kwargs(html_body=hostile))
    html = _part_text(msg, "text/html")

    # The part IS the sanitizer's output (no second, divergent filter).
    assert html == sanitize_html(hostile)
    # And the things that must not reach a recipient's client:
    assert "<script" not in html and "alert(1)" not in html
    assert "onerror" not in html
    assert "javascript:" not in html
    assert "<style" not in html and "display:none" not in html
    assert "<iframe" not in html
    # ... while benign markup survives, so this is not "the sanitizer ate it".
    assert "<h1>Agenda</h1>" in html
    assert "Real content survives." in html


def test_sanitizer_failure_fails_the_send_and_sends_nothing(monkeypatch):
    """Fail closed: if sanitising raises, nothing is sent — never raw HTML."""
    def _boom(html):
        raise RuntimeError("sanitizer exploded")

    monkeypatch.setattr(email_sender, "sanitize_html", _boom)
    patcher, captured = _capture_sendmail()
    with patcher:
        with pytest.raises(RuntimeError):
            send_email(**_base_kwargs(html_body=HTML_BODY))
    assert captured == [], "an unsanitisable body must not reach the wire"


def test_html_body_cannot_inject_headers():
    """html_body is body content, never a header source."""
    _, msg = _send(**_base_kwargs(
        html_body='<p>hello</p>Bcc: attacker@example.com\r\nX-Evil: 1'
    ))

    assert msg["Bcc"] is None
    assert msg["X-Evil"] is None
    assert "X-Evil: 1" in _part_text(msg, "text/html")  # contained in the body


# ── 4. Composition with ics ───────────────────────────────────────────


VALID_ICS = "\n".join([
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "BEGIN:VEVENT",
    "UID:evt-html-1@agents.test.com",
    "SUMMARY:Deploy window",
    "DTSTART:20260701T150000Z",
    "DTEND:20260701T160000Z",
    "END:VEVENT",
    "END:VCALENDAR",
])


def test_html_body_with_ics_drops_no_part():
    """Both alternatives AND both calendar parts survive one message."""
    _, msg = _send(**_base_kwargs(html_body=HTML_BODY, ics=VALID_ICS))

    assert msg.get_content_type() == "multipart/alternative"
    assert _types_in_order(msg) == [
        "text/plain", "text/html", "text/calendar", "application/ics",
    ]
    assert _part_text(msg, "text/plain") == "Please review the table."
    assert "<h1>Deploy window</h1>" in _part_text(msg, "text/html")

    calendar = _part_text(msg, "text/calendar")
    assert "METHOD:REQUEST" in calendar
    assert "ORGANIZER;CN=hermes:mailto:hermes@agents.test.com" in calendar
    assert "ATTENDEE;CN=human;ROLE=REQ-PARTICIPANT:mailto:human@example.com" in calendar
    assert _part_text(msg, "application/ics") == calendar

    cal_part = next(p for p in msg.walk() if p.get_content_type() == "text/calendar")
    assert cal_part.get_param("method") == "REQUEST"


def test_ics_without_html_body_is_unchanged():
    """The MP-17 shape (no HTML alternative) keeps its part list and order."""
    _, msg = _send(**_base_kwargs(ics=VALID_ICS))

    assert msg.get_content_type() == "multipart/alternative"
    assert _types_in_order(msg) == ["text/plain", "text/calendar", "application/ics"]


# ── 5. Wiring: schema -> handler -> sender -> wire ────────────────────


def test_schema_declares_optional_html_body():
    from parousia.guard import mcp_server as mcp_mod
    from parousia.temporal.db import TemporalDB

    def _fake_temporal_db(**kw):
        db = TemporalDB(db_path=":memory:")
        db.connect()
        db.create_tables()
        return db

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(mcp_mod, "load_config", lambda: ParousiaConfig())
        monkeypatch.setattr(mcp_mod, "MemoryRecorder", MagicMock())
        monkeypatch.setattr(mcp_mod, "TemporalDB", _fake_temporal_db)
        import mcp.types as types

        async def run():
            server, _store = mcp_mod._build_server()
            handler = server.request_handlers[types.ListToolsRequest]
            listed = await handler(types.ListToolsRequest(params=None))
            return listed.root.tools

        tools = asyncio.run(run())
    finally:
        monkeypatch.undo()

    schema = next(t for t in tools if t.name == "send_email").inputSchema
    assert "html_body" in schema["properties"]
    assert "html_body" not in schema.get("required", []), "html_body stays optional"
    assert "html" in schema["properties"]["html_body"]["description"].lower()
    # `body` stays the required plain-text fallback.
    assert schema["required"] == ["to", "subject", "body"]


def test_handler_passes_html_body_to_the_sender(monkeypatch):
    """The handler threads html_body through (it does not sanitize or drop it)."""
    from parousia.guard import mcp_server as mcp_mod
    from parousia.guard.rate_limiter import RateLimiter

    captured = {}

    def fake_send(**kw):
        captured.update(kw)
        return "msg-id"

    monkeypatch.setattr(mcp_mod, "_smtp_send", fake_send)
    limiter = MagicMock(spec=RateLimiter)
    limiter.check.return_value = (True, 99, 3600)

    data = json.loads(asyncio.run(mcp_mod._handle_send_email(
        {
            "to": "human@example.com",
            "subject": "Deploy window",
            "body": "Please review.",
            "html_body": HTML_BODY,
        },
        ParousiaConfig(domain="agents.test.com"),
        limiter,
        MagicMock(),
    ))[0].text)

    assert data["sent"] is True
    assert captured["html_body"] == HTML_BODY


def test_end_to_end_handler_to_wire_has_both_parts_and_sanitised_html(monkeypatch):
    """No mocks between the tool handler and the MIME that hits SMTP."""
    from parousia.guard import mcp_server as mcp_mod
    from parousia.guard.rate_limiter import RateLimiter

    patcher, captured = _capture_sendmail()
    limiter = MagicMock(spec=RateLimiter)
    limiter.check.return_value = (True, 99, 3600)

    with patcher:
        data = json.loads(asyncio.run(mcp_mod._handle_send_email(
            {
                "to": "human@example.com",
                "subject": "Deploy window",
                "body": "Please review.",
                "html_body": "<h1>Agenda</h1><script>alert(1)</script>",
            },
            ParousiaConfig(domain="agents.test.com"),
            limiter,
            MagicMock(),
        ))[0].text)

    assert data["sent"] is True
    raw = captured[0]["data"]
    msg = message_from_string(raw)
    assert _types_in_order(msg) == ["text/plain", "text/html"]
    html = _part_text(msg, "text/html")
    assert "<h1>Agenda</h1>" in html
    assert "<script" not in html
