"""Tests for inbound HTML body handling (wi-mp-49).

HTML-only inbound mail (multipart/alternative with no text/plain, or a
single-part text/html) used to store an empty body_text and no
body_html, so confirmation links were unrecoverable. /ingest now
populates body_html from the raw MIME and derives body_text by
stripping tags when no plain-text body exists.
"""
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import pytest
from fastapi.testclient import TestClient

from parousia.guard.rest_server import _extract_html, _html_to_text, app

client = TestClient(app)

HTML_DOC = """<html><head><style>body{color:red}</style></head>
<body><p>Confirm your email:</p>
<p><a href="https://example.com/confirm/abc123">Click to confirm</a></p>
<script>alert("x")</script></body></html>"""


def _mime_multipart_alt(plain: str | None, html: str) -> str:
    msg = MIMEMultipart("alternative")
    msg["From"] = "noreply@example.com"
    msg["To"] = "hermes@agents.test.com"
    msg["Subject"] = "Confirm"
    if plain is not None:
        msg.attach(MIMEText(plain, "plain"))
    msg.attach(MIMEText(html, "html"))
    return msg.as_string()


def _mime_single_html(html: str) -> str:
    msg = MIMEText(html, "html")
    msg["From"] = "noreply@example.com"
    msg["To"] = "hermes@agents.test.com"
    msg["Subject"] = "Confirm"
    return msg.as_string()


def _mime_single_plain(plain: str) -> str:
    msg = MIMEText(plain, "plain")
    msg["From"] = "human@example.com"
    msg["To"] = "hermes@agents.test.com"
    msg["Subject"] = "Hi"
    return msg.as_string()


# ── unit: _extract_html ──


def test_extract_html_from_multipart_alternative():
    out = _extract_html(_mime_multipart_alt("plain body", HTML_DOC))
    assert out is not None and "Click to confirm" in out


def test_extract_html_from_single_part_html():
    out = _extract_html(_mime_single_html(HTML_DOC))
    assert out is not None and "Confirm your email" in out


def test_extract_html_plain_only_returns_none():
    assert _extract_html(_mime_single_plain("just text")) is None


def test_extract_html_malformed_never_raises():
    assert _extract_html("not really mime at all") is None or isinstance(
        _extract_html("not really mime at all"), str
    )
    assert _extract_html("") is None


# ── unit: _html_to_text ──


def test_html_to_text_strips_tags_and_scripts():
    text = _html_to_text(HTML_DOC)
    assert "<" not in text and ">" not in text
    assert "Confirm your email:" in text
    assert "Click to confirm" in text
    assert "example.com/confirm/abc123" not in text  # link target is not text
    assert "alert" not in text  # script body dropped
    assert "color:red" not in text  # style body dropped


# ── integration: /ingest stores the four shapes ──


@pytest.fixture
def ingest_env(tmp_path, monkeypatch):
    from parousia.auth.accounts import AccountStore
    from parousia.config import ParousiaConfig
    from parousia.inbox.inbox_store import InboxStore

    account_store = AccountStore(str(tmp_path / "accounts.db"))
    account_store.connect()
    account_store.ensure_account("hermes", rate_limit_per_hour=100)
    inbox_store = InboxStore(str(tmp_path / "inbox.db"))

    monkeypatch.setattr(
        "parousia.guard.rest_server.load_config", lambda: ParousiaConfig()
    )
    monkeypatch.setattr("parousia.guard.rest_server._account_store", account_store)
    monkeypatch.setattr("parousia.guard.rest_server._inbox_store", inbox_store)
    return inbox_store


def _payload(body: str, raw_mime: str) -> dict:
    return {
        "sender": "noreply@example.com",
        "recipient": "hermes@agents.test.com",
        "subject": "Confirm",
        "body": body,
        "agent_id": "hermes",
        "raw_mime": raw_mime,
    }


def _only_message(inbox_store):
    (msg,) = inbox_store.list_messages("hermes", limit=10)
    return msg


def test_ingest_html_only_multipart_derives_text(ingest_env):
    resp = client.post(
        "/ingest", json=_payload("", _mime_multipart_alt(None, HTML_DOC))
    )
    assert resp.status_code == 200
    msg = _only_message(ingest_env)
    assert msg.body_html is not None and "Click to confirm" in msg.body_html
    assert msg.body_text  # derived, not empty
    assert "Confirm your email:" in msg.body_text
    assert "<p>" not in msg.body_text  # tag-stripped


def test_ingest_plain_plus_html_keeps_plain_text(ingest_env):
    resp = client.post(
        "/ingest",
        json=_payload("the plain version", _mime_multipart_alt("the plain version", HTML_DOC)),
    )
    assert resp.status_code == 200
    msg = _only_message(ingest_env)
    assert msg.body_html is not None
    assert msg.body_text == "the plain version"  # unchanged


def test_ingest_single_part_html_is_stripped(ingest_env):
    resp = client.post("/ingest", json=_payload("", _mime_single_html(HTML_DOC)))
    assert resp.status_code == 200
    msg = _only_message(ingest_env)
    assert msg.body_html is not None
    assert msg.body_text and "<p>" not in msg.body_text


def test_ingest_single_part_plain_unchanged(ingest_env):
    resp = client.post(
        "/ingest", json=_payload("just text", _mime_single_plain("just text"))
    )
    assert resp.status_code == 200
    msg = _only_message(ingest_env)
    assert msg.body_html is None
    assert msg.body_text == "just text"
