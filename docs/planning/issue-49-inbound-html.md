# Issue #49 — Inbound HTML-only mail body extraction

## Classification
**Bug** (data loss). HTML-only inbound mail stores an empty body, so any
confirmation/verification link inside is unrecoverable and a double opt-in
cannot complete. Concrete case: Axios "Future of Energy" confirm mail
(sender/subject/received-at all correct, body empty).

## Root cause (verified against source)
1. `src/parousia/guard/rest_server.py:171` hardcodes `body_html=None`
   (comment: "We don't have HTML in the request").
2. The `body_html` column already exists in `src/parousia/inbox/inbox_store.py`
   (schema) and is already read back by `read_message`, `check_inbox`, and
   `inbox/wait_for.py::extract_links` — it is simply never populated.
3. The `.ics` ingest re-parse (commit `6e7a8f8`, `_ingest_calendar`) already
   walks `raw_mime` for `text/calendar` parts; HTML is the same pattern one
   MIME type over.

## Fix design (small, additive)
1. Add `_extract_html(raw_mime: str) -> str | None` beside `_ingest_calendar`:
   parse `raw_mime` with `email.message_from_string`, walk for the first
   `text/html` part, return its decoded payload (or None).
2. In the `/ingest` handler, populate `body_html` from `_extract_html`.
3. When `body_text` is empty AND `body_html` is present, derive `body_text`
   from the HTML by stripping tags with stdlib `html.parser` (no new
   dependency).
4. No schema change; no new dependency; parse failures log and never bounce.

## Edge cases (must be covered)
- `multipart/alternative` HTML-only -> `body_html` set, `body_text` derived.
- `multipart/alternative` plain + HTML -> `body_text` = plain (unchanged),
  `body_html` set.
- single-part `text/html` -> `body_html` set, `body_text` derived (today this
  stores raw un-stripped HTML — fixed here too).
- single-part `text/plain` -> unchanged (no HTML part).

## Shape
- Files: `rest_server.py` (+1 helper, ~15-25 lines), `tests/` (+ ~60-80 lines).
- New dependency: none. Schema change: none.
- Risk: LOW. Purely additive; plain+HTML and plain-only paths are byte-for-byte
  unchanged.
