# Issue #50 — send_email `html_body` param (outbound HTML)

## Classification
**Feature** (capability gap). Outbound mail is plain-text-only; tables and
structured content cannot be sent. Workaround today: "put it in a linked
document." MEDIUM priority.

## Root cause
`send_email` accepts `to`/`subject`/`body`(plain)/`reply_to`/`from_agent`/`ics`
and always emits a single-part `text/plain` message. No HTML body parameter
exists.

## Fix design
1. Add optional `html_body: str` to the `send_email` schema.
2. When present, emit `multipart/alternative` with `text/plain` + `text/html`.
3. **Sanitise** the HTML before send (see below).
4. `body` (plain) stays **required** as the fallback, so nothing regresses.
5. Compose with `ics` (the MP-17 pattern): calendar part alongside both
   alternatives, no part dropped.

## HTML sanitizer (the security-sensitive part)
Strip-list via stdlib `html.parser` — no heavy dependency, no full whitelist
parser. Remove, at minimum:
- elements: `<script>`, `<style>`, `<iframe>`, `<object>`, `<embed>`, `<form>`
- attributes: all `on*` event handlers (`onclick`, `onerror`, ...)
- `javascript:` URLs in `href`/`src`/`action`/`background`
Rationale: the HTML is agent-generated (semi-trusted), but a forwarded
prompt-injection payload must not reach the recipient's client as executable
markup. Strip-list is the floor, not the ceiling.

## Acceptance criteria
- `send_email(..., html_body="<h1>x</h1>")` -> `multipart/alternative` with
  both `text/plain` and `text/html` parts.
- `<script>` and `onclick`/`onerror`/`javascript:` are stripped from sent HTML.
- Omitting `html_body` preserves single-part `text/plain` exactly.
- `html_body` + `ics` yields a well-formed multipart (neither dropped).

## Shape
- Files: `mcp_server.py` (schema + wiring), `guard/email_sender.py`
  (multipart composition + sanitizer), `tests/` (+ acceptance-criteria tests).
- Estimated ~60-90 lines of code + tests.
- New dependency: none. Schema change: one optional param.
- Risk: MEDIUM — the sanitizer is security-sensitive (line-by-line review
  regardless of author).
