"""MP-17: send_email calendar invites — optional `ics` param + spoof-proofed MIME.

Security posture under test (the "trusted presence" bar):
- ORGANIZER is DERIVED from the authenticated From identity, never agent-supplied
  (an agent-supplied ORGANIZER line in the .ics is stripped, not honored).
- ATTENDEE is derived from the recipient.
- No CRLF header/body injection from any untrusted field (to/subject/ics).
- The plain-text path (no `ics`) is byte-for-byte unchanged.
"""

import asyncio
import json
from email import message_from_string
from unittest.mock import MagicMock, patch

import pytest

from parousia.config import ParousiaConfig
from parousia.guard.email_sender import send_email
from parousia.guard.rate_limiter import RateLimiter


# ── fixtures ──────────────────────────────────────────────────────────


@pytest.fixture
def mock_rate_limiter():
    rl = MagicMock(spec=RateLimiter)
    rl.check.return_value = (True, 99, 3600)
    return rl


@pytest.fixture
def mock_redis_client():
    return MagicMock()


def _capture_sendmail():
    """Patch smtplib.SMTP; return (mock_instance, call_capture list)."""
    captured = []

    class _Capture:
        def __init__(self):
            self.sendmail = MagicMock(side_effect=self._sendmail)

        def _sendmail(self, from_addr, to_addrs, msg_data, **kw):
            captured.append(
                {"from_addr": from_addr, "to_addrs": to_addrs, "data": msg_data}
            )
            return {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    instance = _Capture()
    patcher = patch("smtplib.SMTP", return_value=instance)
    return patcher, captured


def _send(**kw):
    """Call send_email under a captured SMTP; return the raw message string."""
    patcher, captured = _capture_sendmail()
    with patcher:
        send_email(**kw)
    assert captured, "sendmail was not called"
    return captured[0]["data"]


VALID_ICS = "\n".join(
    [
        "BEGIN:VCALENDAR",
        "PRODID:-//Parousia//Temporal Export//EN",
        "VERSION:2.0",
        "BEGIN:VEVENT",
        "UID:evt-123@agents.test.com",
        "SUMMARY:Deploy window",
        "DTSTART:20260701T150000Z",
        "DTEND:20260701T160000Z",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
)


# ── 1. MCP tool schema ───────────────────────────────────────────────


def test_send_email_schema_declares_optional_ics(monkeypatch):
    """The send_email tool schema carries `ics` (optional), never `raw_mime`."""
    from parousia.guard import mcp_server as mcp_mod
    from parousia.temporal.db import TemporalDB

    def _fake_temporal_db(**kw):
        db = TemporalDB(db_path=":memory:")
        db.connect()
        db.create_tables()
        return db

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
    tool = next(t for t in tools if t.name == "send_email")
    schema = tool.inputSchema

    assert "ics" in schema["properties"], "send_email must declare `ics`"
    assert "ics" not in schema.get("required", []), "`ics` stays optional"
    assert "text/calendar" in schema["properties"]["ics"]["description"]
    # MP-17: a verbatim MIME blob would let a caller spoof From/ORGANIZER.
    assert "raw_mime" not in schema["properties"], "raw_mime must NOT exist"
    # The plain required set is unchanged.
    assert schema["required"] == ["to", "subject", "body"]

# ── 2. MIME structure with `ics` ──────────────────────────────────────


def test_ics_send_is_multipart_alternative_with_calendar_parts():
    """send_email(ics=...) → multipart/alternative: text/plain +
    text/calendar;method=REQUEST + application/ics attachment."""
    raw = _send(
        to="human@example.com",
        subject="Deploy window",
        body="Please review.",
        from_addr="hermes@agents.test.com",
        ics=VALID_ICS,
    )
    msg = message_from_string(raw)

    assert msg.get_content_type() == "multipart/alternative"
    parts = list(msg.walk())
    # walk() yields the container first; then the three parts in order.
    payload_parts = [p for p in parts if p.get_content_type() != "multipart/alternative"]

    types_in_order = [p.get_content_type() for p in payload_parts]
    assert types_in_order == ["text/plain", "text/calendar", "application/ics"]

    cal = payload_parts[1]
    assert cal.get_param("method") == "REQUEST"
    assert "REQUEST" in (cal.get_param("method") or "")

    # application/ics attachment part carries the same VEVENT payload.
    att = payload_parts[2]
    assert att.get_param("method") != "REQUEST"
    assert att.get_payload()  # base64 body present


def test_ics_body_contains_method_request_in_calendar_part():
    """METHOD:REQUEST must appear in BOTH the part Content-Type and the
    .ics body (the #1 Outlook failure mode is a mismatch)."""
    raw = _send(
        to="human@example.com",
        subject="Deploy window",
        body="Please review.",
        from_addr="hermes@agents.test.com",
        ics=VALID_ICS,
    )
    msg = message_from_string(raw)
    cal = next(p for p in msg.walk() if p.get_content_type() == "text/calendar")
    body = cal.get_payload(decode=True).decode("utf-8")
    assert "METHOD:REQUEST" in body

    # The attachment carries the enriched payload too.
    att = next(p for p in msg.walk() if p.get_content_type() == "application/ics")
    att_body = att.get_payload(decode=True).decode("utf-8")
    assert "METHOD:REQUEST" in att_body


def test_send_email_without_ics_stays_plain_text():
    """No `ics` → byte-for-byte the old behavior: a plain MIMEText."""
    raw = _send(
        to="human@example.com",
        subject="Test",
        body="Hello",
        from_addr="hermes@agents.test.com",
    )
    msg = message_from_string(raw)
    assert msg.get_content_type() == "text/plain"
    assert msg["From"] == "hermes@agents.test.com"
    assert msg["To"] == "human@example.com"
    assert msg["Subject"] == "Test"


# ── 3. Security: derived ORGANIZER/ATTENDEE, spoof + injection resistance ──


FORGED_ICS = "\n".join(
    [
        "BEGIN:VCALENDAR",
        "PRODID:-//Evil//Forge//EN",
        "VERSION:2.0",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        "ORGANIZER;CN=Fake Boss:mailto:boss@attacker.example",
        "ATTENDEE;CN=Pwned Victim:mailto:victim@corp.example",
        "UID:evt-123@agents.test.com",
        "SUMMARY:Deploy window",
        "DTSTART:20260701T150000Z",
        "DTEND:20260701T160000Z",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
)


def _calendar_body(raw: str) -> str:
    msg = message_from_string(raw)
    cal = next(p for p in msg.walk() if p.get_content_type() == "text/calendar")
    return cal.get_payload(decode=True).decode("utf-8")


def test_organizer_is_derived_not_agent_supplied():
    """ORGANIZER comes from the authenticated From identity; a forged
    ORGANIZER (and any METHOD/ATTENDEE) in the agent-supplied .ics is
    stripped, never honored."""
    raw = _send(
        to="human@example.com",
        subject="Deploy window",
        body="Please review.",
        from_addr="hermes@agents.test.com",
        ics=FORGED_ICS,
    )
    body = _calendar_body(raw)

    # Derived organizer: the account's own address, CN = local part.
    assert "ORGANIZER;CN=hermes:mailto:hermes@agents.test.com" in body
    # The forged organizer is gone.
    assert "boss@attacker.example" not in body
    # A forged METHOD:PUBLISH is never silently honored.
    assert "METHOD:PUBLISH" not in body
    assert "METHOD:REQUEST" in body


def test_attendee_is_derived_from_recipient():
    """ATTENDEE comes from `to` (ROLE=REQ-PARTICIPANT); forged ATTENDEE
    lines from the .ics payload are stripped."""
    raw = _send(
        to="human@example.com",
        subject="Deploy window",
        body="Please review.",
        from_addr="hermes@agents.test.com",
        ics=FORGED_ICS,
    )
    body = _calendar_body(raw)

    assert "ATTENDEE;CN=human;ROLE=REQ-PARTICIPANT:mailto:human@example.com" in body
    # The forged attendee is gone.
    assert "victim@corp.example" not in body
    assert "ATTENDEE;CN=Pwned" not in body


def test_crlf_injection_via_to_and_subject_cannot_add_headers():
    """`to`/`subject` carrying CRLF header-breakout payloads must not
    produce new headers in the sent message."""
    inject_to = "human@example.com\r\nBcc: attacker@evil.example"
    inject_subject = "Deploy\r\nBcc: pwned@evil.example"
    raw = _send(
        to=inject_to,
        subject=inject_subject,
        body="Hello",
        from_addr="hermes@agents.test.com",
        ics=VALID_ICS,
    )
    msg = message_from_string(raw)
    header_names = [k.lower() for k in msg.keys()]
    assert "bcc" not in header_names, "CRLF broke out into a Bcc header"
    # The injected text survives only flattened inside the header value.
    assert "attacker@evil.example" in msg["To"]
    assert "\r" not in msg["To"] and "\n" not in msg["To"]


def test_crlf_in_to_cannot_inject_ics_property_lines():
    """A CRLF payload inside `to` is flattened before it reaches the
    ATTENDEE derivation, so it cannot forge new .ics property lines."""
    inject_to = "human@example.com\r\nORGANIZER:mailto:evil@evil.example"
    raw = _send(
        to=inject_to,
        subject="Deploy window",
        body="Hello",
        from_addr="hermes@agents.test.com",
        ics=VALID_ICS,
    )
    body = _calendar_body(raw)
    # Exactly one ORGANIZER line — the derived one; the forged text was
    # flattened into the ATTENDEE *value* (inert), never its own property line.
    organizer_lines = [l for l in body.split("\r\n") if l.upper().startswith("ORGANIZER")]
    assert organizer_lines == ["ORGANIZER;CN=hermes:mailto:hermes@agents.test.com"]
    ics_lines = body.split("\r\n")
    assert "ORGANIZER:mailto:evil@evil.example" not in ics_lines


def test_uid_preserved_from_payload_when_present():
    raw = _send(
        to="human@example.com",
        subject="Deploy window",
        body="Hello",
        from_addr="hermes@agents.test.com",
        ics=VALID_ICS,
    )
    body = _calendar_body(raw)
    assert "UID:evt-123@agents.test.com" in body


def test_uid_generated_when_missing_from_payload():
    ics_no_uid = "\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "BEGIN:VEVENT",
            "SUMMARY:Ad hoc sync",
            "DTSTART:20260701T150000Z",
            "DTEND:20260701T160000Z",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    raw = _send(
        to="human@example.com",
        subject="Sync",
        body="Hello",
        from_addr="hermes@agents.test.com",
        ics=ics_no_uid,
    )
    body = _calendar_body(raw)
    uid_lines = [l for l in body.split("\r\n") if l.upper().startswith("UID:")]
    assert len(uid_lines) == 1
    # Stable, derived from the sending domain (make_msgid), no angle brackets.
    assert "agents.test.com" in uid_lines[0]
    assert "<" not in uid_lines[0]


def test_to_ics_output_composes_into_a_valid_invite():
    """MP-17 section 4: schedule_event -> TemporalExport.to_ics ->
    send_email(ics=...) must produce a valid, spoof-proofed invitation."""
    from parousia.temporal.export import TemporalExport

    event_row = {
        "event_id": "hermes:e6",
        "title": "Deploy Parousia v0.6.0",
        "start_time": "2026-07-01T15:00:00+00:00",
        "end_time": "2026-07-01T16:00:00+00:00",
    }
    ics_payload = TemporalExport.to_ics(event_row)
    # to_ics carries UID and DTSTART/DTEND but no METHOD — the sender injects it.
    assert "UID:" in ics_payload
    assert "DTSTART" in ics_payload
    assert "DTEND" in ics_payload
    assert "METHOD:" not in ics_payload

    raw = _send(
        to="human@example.com",
        subject="Deploy Parousia v0.6.0",
        body="See invite.",
        from_addr="hermes@agents.test.com",
        ics=ics_payload,
    )
    body = _calendar_body(raw)
    assert "METHOD:REQUEST" in body
    assert "DTSTART" in body
    assert "ORGANIZER;CN=hermes:mailto:hermes@agents.test.com" in body


# ── 4. Handler wiring: `ics` flows through _handle_send_email ─────────


def _run_send_email(
    arguments, config, rate_limiter, redis_client,
    account=None, account_store=None, temporal_db=None,
):
    """Helper: synchronously invoke the async _handle_send_email.

    `temporal_db` mirrors the server's wiring (mcp_server passes its own
    connected TemporalDB); section 5 passes a real one so the sender-side
    scheduling under test is exercised against a real store.
    """
    from parousia.guard.mcp_server import _handle_send_email

    return asyncio.run(
        _handle_send_email(
            arguments, config, rate_limiter, redis_client, account, account_store,
            temporal_db=temporal_db,
        )
    )


def test_handle_send_email_passes_ics_to_sender(mock_rate_limiter, mock_redis_client, monkeypatch):
    """The MCP handler threads `ics` into _smtp_send (the enrichment and
    MIME construction live in the sender, mcp_server only passes it)."""
    from parousia.guard import mcp_server as mcp_mod

    captured = {}

    def fake_send(**kw):
        captured.update(kw)
        return "msg-id"

    monkeypatch.setattr(mcp_mod, "_smtp_send", fake_send)

    config = ParousiaConfig(domain="agents.test.com")
    arguments = {
        "to": "human@example.com",
        "subject": "Deploy window",
        "body": "Please review.",
        "ics": VALID_ICS,
    }
    result = _run_send_email(arguments, config, mock_rate_limiter, mock_redis_client)
    data = json.loads(result[0].text)
    assert data["sent"] is True, data
    assert captured["ics"] == VALID_ICS
    assert captured["from_addr"] == "default@agents.test.com"
    assert captured["to"] == "human@example.com"


def test_handle_send_email_without_ics_omits_ics_kwarg(
    mock_rate_limiter, mock_redis_client, monkeypatch
):
    """No `ics` → the sender is called without an ics payload (the
    plain-text path is not a calendar send)."""
    from parousia.guard import mcp_server as mcp_mod

    captured = {}

    def fake_send(**kw):
        captured.update(kw)
        return "msg-id"

    monkeypatch.setattr(mcp_mod, "_smtp_send", fake_send)

    config = ParousiaConfig(domain="agents.test.com")
    arguments = {
        "to": "human@example.com",
        "subject": "Hi",
        "body": "Hello",
    }
    result = _run_send_email(arguments, config, mock_rate_limiter, mock_redis_client)
    data = json.loads(result[0].text)
    assert data["sent"] is True, data
    assert "ics" not in captured or captured.get("ics") is None


def test_rate_limiter_governs_ics_sends(mock_redis_client, tmp_path, monkeypatch):
    """The `ics` path goes through the same rate_limiter.check gate: a
    denied quota refuses the calendar send exactly like a plain send."""
    from parousia.auth.accounts import AccountStore
    from parousia.guard import mcp_server as mcp_mod
    from parousia.guard.mcp_server import _handle_send_email

    monkeypatch.setattr(mcp_mod, "_smtp_send", lambda **kw: "msg-id")
    config = ParousiaConfig(domain="agents.test.com")
    store = AccountStore(str(tmp_path / "rl.db"))
    store.connect()
    try:
        store.ensure_account("agent-a", rate_limit_per_hour=100)

        sent = []
        calls = []

        def deny_then_allow(agent_id, per_agent_limit=None):
            calls.append(1)
            if len(calls) == 1:
                return (False, 0, 60)  # first check denies
            sent.append("sent")
            return (True, 99, 3600)  # subsequent checks allow

        rl = MagicMock(spec=RateLimiter)
        rl.check.side_effect = deny_then_allow

        async def run():
            return await _handle_send_email(
                {
                    "to": "human@example.com",
                    "subject": "Deploy window",
                    "body": "Please review.",
                    "from_agent": "agent-a",
                    "ics": VALID_ICS,
                },
                config, rl, mock_redis_client,
                account=None, account_store=store,
            )

        # First call: limiter denies — refused, nothing "sent".
        data = json.loads(asyncio.run(run())[0].text)
        assert data["sent"] is False
        assert data["error"] == "rate_limit_exceeded"
        assert sent == []

        # Second call: limiter allows — the invite sends.
        data2 = json.loads(asyncio.run(run())[0].text)
        assert data2["sent"] is True, data2
    finally:
        store.close()


# ── 5. Sender-side scheduling (Finding A, slice 1) ────────────────────
#
# Slice 1: send_email(ics=...) must ALSO create the event on the SENDER's own
# calendar and hand its id back, so an emailed invite stops being
# fire-and-forget (before this, only the recipient's side ever got an event,
# and the sender held nothing it could verify or cancel — the "stranded
# invite" trap).
#
# These tests drive a REAL TemporalDB through the REAL ingest path and the
# REAL cancel_event dispatch: mocking the store would prove nothing about the
# invariant at stake ("the invite is in the sender's DB, confirmed, and
# cancelable by the id we returned"). This is also the no-mock coverage that
# conventional coverage misses — the branch that creates the event is the
# whole slice, and a mocked db would still "cover" it while doing nothing.
#
# Mutation check — what production deletion reddens each test below:
# * delete the `_schedule_sender_side_invite(...)` call in _handle_send_email
#   → every test here fails (no event_id, empty DB);
# * move the scheduling above the SMTP send → the send-failure test fails;
# * create the event unconditionally instead of only when `ics` is set → the
#   no-ics test fails;
# * return the full `agent:e1` id instead of the short form → the id-shape
#   assertion and the cancel round-trip fail;
# * drop the UID-based reuse → the repeat-send test fails.


def _sender_db(tmp_path):
    """A real TemporalDB on a temp file — the store the server would use."""
    from parousia.temporal.db import TemporalDB

    db = TemporalDB(str(tmp_path / "temporal.db"))
    db.connect()
    db.create_tables()
    return db


def _cancel(handler_db, event_id, agent_id):
    """Cancel through the real tool dispatch (the path an agent's cancel_event
    call takes), not by poking the db directly."""
    from parousia.temporal.tools import TemporalToolHandlers

    handlers = TemporalToolHandlers(ParousiaConfig(domain="agents.test.com"), handler_db)
    return json.loads(handlers.dispatch("cancel_event", {"event_id": event_id}, agent_id))


def test_ics_invite_is_scheduled_on_the_senders_calendar_and_cancelable(
    mock_rate_limiter, mock_redis_client, monkeypatch, tmp_path
):
    """The slice's headline claim, end to end: the id we return is a real
    event in the sender's DB (confirmed, documented source marker) and is
    exactly what cancel_event takes."""
    from parousia.guard import mcp_server as mcp_mod

    monkeypatch.setattr(mcp_mod, "_smtp_send", lambda **kw: "msg-id")
    db = _sender_db(tmp_path)

    data = json.loads(
        _run_send_email(
            {
                "to": "human@example.com",
                "subject": "Deploy window",
                "body": "See invite.",
                "ics": VALID_ICS,
            },
            ParousiaConfig(domain="agents.test.com"), mock_rate_limiter,
            mock_redis_client, temporal_db=db,
        )[0].text
    )

    assert data["sent"] is True
    assert data["message_id"] == "msg-id"
    # Returned in the same short form schedule_event returns and cancel_event
    # accepts ('e1'), not the internal 'default:e1'.
    assert data["event_id"] == "e1", data

    events = db.get_events("default", limit=10)
    assert len(events) == 1, events
    assert events[0]["id"] == "default:e1"
    assert events[0]["title"] == "Deploy window"
    assert events[0]["status"] == "confirmed"
    # The same documented marker an *ingested* invite carries
    # (docs/capabilities/temporal.md: `source: ics_import`), because the
    # sender-side copy reuses the inbound ingest rather than re-implementing
    # iCalendar parsing.
    assert events[0]["source"] == "ics_import"
    assert json.loads(events[0]["metadata"])["uid"] == "evt-123@agents.test.com"

    # The point of the slice: the sender can withdraw its own copy.
    out = _cancel(db, data["event_id"], "default")
    assert out["cancelled"] is True, out
    assert out["title"] == "Deploy window"
    assert json.loads(
        _run_send_email(
            {"to": "human@example.com", "subject": "Deploy window", "body": "See invite."},
            ParousiaConfig(domain="agents.test.com"), mock_rate_limiter, mock_redis_client,
            temporal_db=db,
        )[0].text
    )["sent"] is True  # (plain send still works with a db attached)
    assert db.get_events("default", status="cancelled", limit=10)[0]["id"] == "default:e1"


def test_send_email_without_ics_returns_no_event_id_and_touches_no_calendar(
    mock_rate_limiter, mock_redis_client, monkeypatch, tmp_path
):
    """The plain-text path stays byte-for-byte what it was: no `event_id` key
    at all (omitted, not null) and no event created."""
    from parousia.guard import mcp_server as mcp_mod

    monkeypatch.setattr(mcp_mod, "_smtp_send", lambda **kw: "msg-id")
    db = _sender_db(tmp_path)

    data = json.loads(
        _run_send_email(
            {"to": "human@example.com", "subject": "Deploy window", "body": "Plain."},
            ParousiaConfig(domain="agents.test.com"), mock_rate_limiter,
            mock_redis_client, temporal_db=db,
        )[0].text
    )

    assert data["sent"] is True
    assert "event_id" not in data, data
    assert "event_warnings" not in data, data
    assert db.get_events("default", limit=10) == []


def test_failed_send_does_not_schedule_the_invite(
    mock_rate_limiter, mock_redis_client, monkeypatch, tmp_path
):
    """Ordering: the event is written only AFTER a successful SMTP send, so a
    returned event_id always means the invite actually went out. A failed send
    must leave the calendar untouched (no phantom event for an email nobody
    received)."""
    from parousia.guard import mcp_server as mcp_mod

    def boom(**kw):
        raise RuntimeError("smtp down")

    monkeypatch.setattr(mcp_mod, "_smtp_send", boom)
    db = _sender_db(tmp_path)

    data = json.loads(
        _run_send_email(
            {
                "to": "human@example.com",
                "subject": "Deploy window",
                "body": "See invite.",
                "ics": VALID_ICS,
            },
            ParousiaConfig(domain="agents.test.com"), mock_rate_limiter,
            mock_redis_client, temporal_db=db,
        )[0].text
    )

    assert data["sent"] is False
    assert "event_id" not in data, data
    assert db.get_events("default", limit=10) == []


def test_authenticated_sender_schedules_under_its_own_agent_id(
    mock_rate_limiter, mock_redis_client, monkeypatch, tmp_path
):
    """Scope claim: the event lands on the SENDER's agent_id — the
    authenticated account — not the 'default' stdio sentinel."""
    from parousia.auth.accounts import Account
    from parousia.guard import mcp_server as mcp_mod

    monkeypatch.setattr(mcp_mod, "_smtp_send", lambda **kw: "msg-id")
    db = _sender_db(tmp_path)

    acct = Account(
        account_id="agent-x", api_key_hash="h", tier="free",
        status="active", rate_limit_per_hour=100,
    )
    store = MagicMock()
    store.get_account.return_value = acct

    data = json.loads(
        _run_send_email(
            {
                "to": "human@example.com",
                "subject": "Deploy window",
                "body": "See invite.",
                "ics": VALID_ICS,
            },
            ParousiaConfig(domain="agents.test.com"), mock_rate_limiter,
            mock_redis_client, account=acct, account_store=store, temporal_db=db,
        )[0].text
    )

    assert data["event_id"] == "e1", data
    assert [e["id"] for e in db.get_events("agent-x", limit=10)] == ["agent-x:e1"]
    assert db.get_events("default", limit=10) == []
    # And it is cancelable by the identity that owns it.
    assert _cancel(db, data["event_id"], "agent-x")["cancelled"] is True


def test_repeated_send_of_the_same_uid_reuses_the_scheduled_event(
    mock_rate_limiter, mock_redis_client, monkeypatch, tmp_path
):
    """Reuse beats re-implementation: because the sender-side copy goes through
    parse_ics, its UID idempotency comes along for free — re-sending the same
    invite returns the same id and does not double-book the sender."""
    from parousia.guard import mcp_server as mcp_mod

    monkeypatch.setattr(mcp_mod, "_smtp_send", lambda **kw: "msg-id")
    db = _sender_db(tmp_path)
    config = ParousiaConfig(domain="agents.test.com")
    args = {
        "to": "human@example.com",
        "subject": "Deploy window",
        "body": "See invite.",
        "ics": VALID_ICS,
    }

    first = json.loads(
        _run_send_email(args, config, mock_rate_limiter, mock_redis_client, temporal_db=db)[0].text
    )
    second = json.loads(
        _run_send_email(args, config, mock_rate_limiter, mock_redis_client, temporal_db=db)[0].text
    )

    assert first["sent"] is True and second["sent"] is True
    assert first["event_id"] == second["event_id"] == "e1"
    assert len(db.get_events("default", limit=10)) == 1


def test_unparseable_ics_reports_no_event_id_instead_of_inventing_one(
    mock_rate_limiter, mock_redis_client, monkeypatch, tmp_path
):
    """Fail-soft, never fabricated: the mail is already delivered, so an
    unusable payload yields event_id=None plus a warning naming why — not an
    exception and not an invented id."""
    from parousia.guard import mcp_server as mcp_mod

    monkeypatch.setattr(mcp_mod, "_smtp_send", lambda **kw: "msg-id")
    db = _sender_db(tmp_path)

    data = json.loads(
        _run_send_email(
            {
                "to": "human@example.com",
                "subject": "Deploy window",
                "body": "See invite.",
                "ics": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nSUMMARY:No times\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
            },
            ParousiaConfig(domain="agents.test.com"), mock_rate_limiter,
            mock_redis_client, temporal_db=db,
        )[0].text
    )

    assert data["sent"] is True
    assert data["event_id"] is None, data
    assert data["event_warnings"], data
    assert db.get_events("default", limit=10) == []


def test_send_email_with_ics_without_a_temporal_store_still_sends(
    mock_rate_limiter, mock_redis_client, monkeypatch
):
    """Fail-soft on wiring too: a caller that passes no store (stdio tool call
    outside the server wiring) still gets its email sent; the sender-side copy
    is reported as unavailable rather than exploding."""
    from parousia.guard import mcp_server as mcp_mod

    monkeypatch.setattr(mcp_mod, "_smtp_send", lambda **kw: "msg-id")

    data = json.loads(
        _run_send_email(
            {
                "to": "human@example.com",
                "subject": "Deploy window",
                "body": "See invite.",
                "ics": VALID_ICS,
            },
            ParousiaConfig(domain="agents.test.com"), mock_rate_limiter,
            mock_redis_client, temporal_db=None,
        )[0].text
    )

    assert data["sent"] is True
    assert data["event_id"] is None
    assert data["event_warnings"] == [
        "invite not scheduled on the sender's calendar: temporal store unavailable"
    ]


def test_server_wiring_hands_its_own_temporal_store_to_send_email(
    monkeypatch, tmp_path
):
    """The wiring that makes the slice real, driven through the REAL dispatch.

    Every other test in this section passes `temporal_db=` explicitly, so a
    dropped `temporal_db=temporal_db` at the send_email dispatch site in
    `_build_server` — exactly the kind of one-token regression that silently
    turns the feature back off in production — would leave them all green.
    This test goes through the registered CallToolRequest handler over the
    server's OWN TemporalDB instance instead.

    Mutation check: delete `, temporal_db=temporal_db` from the send_email
    dispatch in _build_server → this test fails; no other test in the suite does.
    """
    import fakeredis
    import mcp.types as types

    from parousia.guard import mcp_server as mcp_mod
    from parousia.temporal.db import TemporalDB as RealTemporalDB

    built = []

    def factory(*a, **kw):
        # The store _build_server creates, diverted to a temp file so the
        # assertion is about the server's own instance.
        db = RealTemporalDB(str(tmp_path / "server-temporal.db"))
        built.append(db)
        return db

    monkeypatch.setattr(
        mcp_mod, "load_config", lambda: ParousiaConfig(domain="agents.test.com")
    )
    monkeypatch.setattr(
        "parousia.guard.mcp_server.redis_lib.Redis", lambda **kw: fakeredis.FakeRedis()
    )
    monkeypatch.setattr(mcp_mod, "TemporalDB", factory)
    monkeypatch.setattr(mcp_mod, "MemoryRecorder", MagicMock)
    monkeypatch.setattr(mcp_mod, "_smtp_send", lambda **kw: "msg-id")

    server, _account_store = mcp_mod._build_server()
    assert built, "the server never built a temporal store"

    async def run():
        handler = server.request_handlers[types.CallToolRequest]
        result = await handler(
            types.CallToolRequest(
                params=types.CallToolRequestParams(
                    name="send_email",
                    arguments={
                        "to": "human@example.com",
                        "subject": "Deploy window",
                        "body": "See invite.",
                        "ics": VALID_ICS,
                    },
                )
            )
        )
        return result.root.content[0].text

    data = json.loads(asyncio.run(run()))

    assert data["sent"] is True, data
    assert data["event_id"] == "e1", data
    assert [e["id"] for e in built[0].get_events("default", limit=10)] == ["default:e1"]
