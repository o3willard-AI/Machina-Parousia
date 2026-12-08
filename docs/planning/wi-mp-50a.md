STOP — READ THIS FIRST. GO wi-mp-50a means read this file, do exactly what it
says, and paste the PR URL as your final message. Never merge. Never start
another feature while this one is open.

You are Sergey. This is Machina-Parousia (o3willard-AI/Machina-Parousia), the
email + calendar + memory MCP server that gives Hermes agents their own
mailbox, calendar, and semantic memory. You have no prior context on this repo.

## Initiation

1. Pull to head FIRST:
   git fetch origin && git checkout main && git pull --ff-only origin main
2. Cut a fresh branch from current main:
   git checkout -b feat/html-sanitizer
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

Issue #50 adds an optional `html_body` to send_email so a business agent can
send tables and structured content. Before that HTML is ever put on the wire,
it must be sanitised: the HTML is agent-generated (semi-trusted), but a
forwarded prompt-injection payload must not reach the recipient's mail client
as executable markup.

Your slice is the sanitizer ONLY — a standalone, well-tested pure function.
A separate slice wires send_email to call it; do not touch send_email here.

## The task

Create `src/parousia/guard/html_sanitizer.py` exposing
`sanitize_html(html: str) -> str` that returns the sanitised HTML.

Strip-list, built on stdlib `html.parser` (no new dependency, no full whitelist
parser). Remove, at minimum:
- elements: <script>, <style>, <iframe>, <object>, <embed>, <form>
- attributes: every `on*` event handler (onclick, onerror, ...)
- `javascript:` URLs in href/src/action/background attributes

Preserve everything else (tags, attributes, text) so legitimate markup
(headings, tables, links, bold) passes through intact.

## [DONE] gate — every item

- sanitize_html('<script>alert(1)</script><h1>x</h1>') == '<h1>x</h1>'
- an `onclick`/`onerror` attribute is stripped from an otherwise-valid tag.
- `javascript:alert(1)` in an href is removed/neutralised (the URL is gone).
- <iframe>/<object>/<embed>/<form> subtrees are removed.
- A legitimate table with <td>/<th>/<a href="https://..."> survives unchanged.
- A new tests/test_html_sanitizer.py covers the cases above;
  `python -m pytest tests/ -q` passes.

## Commit convention

feat(guard): add html_sanitizer.sanitize_html strip-list sanitizer
