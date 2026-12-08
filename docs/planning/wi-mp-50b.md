STOP — READ THIS FIRST. GO wi-mp-50b means read this file, do exactly what it
says, and paste the PR URL as your final message. Never merge. Never start
another feature while this one is open.

You are Mark. This is Machina-Parousia (o3willard-AI/Machina-Parousia), the
email + calendar + memory MCP server that gives Hermes agents their own
mailbox, calendar, and semantic memory. You have no prior context on this repo.

## Initiation

1. Pull to head FIRST:
   git fetch origin && git checkout main && git pull --ff-only origin main
2. Cut a fresh branch from current main:
   git checkout -b feat/send-email-html-body
3. Implement end-to-end, satisfy the [DONE] gate, push, and paste the PR URL.
   Do NOT merge.

## Repo layout

- src/parousia/guard/mcp_server.py — MCP tool handlers (send_email lives here).
- src/parousia/guard/email_sender.py — SMTP/MIME send path (ics param, MP-17).
- src/parousia/guard/rest_server.py — REST /ingest handler (inbound mail).
- src/parousia/guard/parousia_pipe.py — Postfix pipe (hands raw_mime to /ingest).
- src/parousia/inbox/inbox_store.py — inbox_messages schema (body_text, body_html).
- tests/ — pytest suite (test_email_ics.py, test_mcp_temporal.py, ...).

Test command: python -m pytest tests/ -q   (the repo is Python; the project venv
is at /opt/parousia/.venv on the VPS, or use your local checkout's python).

## Dependencies

No new dependency. Use the stdlib (html.parser) only.

## Background

send_email is plain-text-only today: it accepts to/subject/body(plain)/
reply_to/from_agent/ics and always emits single-part text/plain. Issue #50 adds
an optional `html_body` so a business agent can send tables and structured
content. The `ics` param (MP-17) proved the multipart pattern works.

DEPENDENCY: this slice calls `sanitize_html` from
`src/parousia/guard/html_sanitizer.py` (wi-mp-50a). That module should already
be on main when you pull to head. If it is not there yet, stop and report that
the dependency is missing — do not re-implement the sanitizer.

## The task

1. Add optional `html_body: str` to the send_email schema (mcp_server.py).
2. When `html_body` is present, emit `multipart/alternative` with BOTH
   text/plain (the existing `body`) and text/html (sanitize_html(html_body)).
3. `body` (plain) stays REQUIRED as the fallback; omitting html_body must
   preserve today's single-part text/plain exactly.
4. Compose with `ics` when both are set (calendar part alongside both
   alternatives; no part dropped).
5. No new dependency.

## [DONE] gate — every item

- send_email(..., html_body='<h1>x</h1>') -> multipart/alternative with both
  text/plain and text/html parts.
- The sent html part is passed through sanitize_html (a script/onclick in
  html_body does not survive).
- Omitting html_body yields single-part text/plain, byte-for-byte unchanged.
- html_body + ics yields a well-formed multipart with neither part dropped.
- New tests in tests/test_email_ics.py (or a new test_email_html.py) cover the
  above; `python -m pytest tests/ -q` passes.

## Commit convention

feat(guard): send_email optional html_body via multipart/alternative (sanitised)
