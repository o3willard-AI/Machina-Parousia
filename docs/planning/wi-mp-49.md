STOP — READ THIS FIRST. GO wi-mp-49 means read this file, do exactly what it
says, and paste the PR URL as your final message. Never merge. Never start
another feature while this one is open.

You are Mike. This is Machina-Parousia (o3willard-AI/Machina-Parousia), the
email + calendar + memory MCP server that gives Hermes agents their own
mailbox, calendar, and semantic memory. You have no prior context on this repo.

## Initiation

1. Pull to head FIRST:
   git fetch origin && git checkout main && git pull --ff-only origin main
2. Cut a fresh branch from current main:
   git checkout -b fix/inbound-html-body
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

## Background (the bug)

Inbound mail that is HTML-only (a `multipart/alternative` with a `text/html`
part but no `text/plain`, or a single-part `text/html`) is stored with an
empty body: read_message returns body_text="" and body_html=None. Any
confirmation/verification link inside is unrecoverable, so a double opt-in
cannot complete (real case: an Axios confirmation mail).

Root cause (verified):
- src/parousia/guard/rest_server.py line ~171 hardcodes `body_html=None`
  (comment "We don't have HTML in the request").
- The body_html column ALREADY exists in inbox_store.py and is already read
  back by read_message / check_inbox / extract_links — it is just never
  populated.
- The .ics re-parse (`_ingest_calendar`, same file) already walks raw_mime for
  text/calendar parts. HTML is the same pattern, one MIME type over.

## The task

1. Add `_extract_html(raw_mime: str) -> str | None` next to `_ingest_calendar`:
   parse raw_mime (email.message_from_string), walk for the first text/html
   part, return its decoded payload (or None).
2. In the /ingest handler, populate `body_html` from `_extract_html(request.raw_mime)`.
3. When `body_text` is empty AND `body_html` is present, derive `body_text` from
   the HTML by stripping tags with stdlib `html.parser` (no new dependency).
4. No schema change. Parse failures log and never bounce.

## [DONE] gate — every item

- HTML-only multipart -> body_html set AND body_text derived (tag-stripped).
- plain + HTML multipart -> body_text stays the plain text (unchanged), body_html set.
- single-part text/html -> body_html set AND body_text derived (today this
  stores raw un-stripped HTML — fix it).
- single-part text/plain -> unchanged (no HTML part, no body_html).
- New tests cover all four shapes above; `python -m pytest tests/ -q` passes.

## Commit convention

fix(inbox): populate body_html from HTML-only inbound mail; derive body_text
