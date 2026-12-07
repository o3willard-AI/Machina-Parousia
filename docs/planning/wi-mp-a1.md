# wi-mp-a1 — send_email(ics) returns the sender-side event_id

STOP — READ THIS FIRST. GO wi-mp-a1 means read this file, do exactly what it
says, and paste the PR URL as your final message. Never merge. Never start
another feature while this one is open.

You are Mark. This is Machina-Parousia (o3willard-AI/Machina-Parousia), the
email + calendar + memory MCP server that gives Hermes agents their own
mailbox, calendar, and semantic memory. You have no prior context on this repo.

## Initiation

1. Pull to head FIRST:
   git fetch origin && git checkout main && git pull --ff-only origin main
2. Cut a fresh branch from current main:
   git checkout -b fix/send-email-ics-event-id
3. Implement end-to-end, satisfy the [DONE] gate, push, and paste the PR URL.
   Do NOT merge.

## Repo layout

- src/parousia/guard/mcp_server.py — MCP tool handlers (send_email lives here).
- src/parousia/guard/email_sender.py — SMTP/MIME send path (the `ics` param, MP-17).
- src/parousia/temporal/db.py — TemporalDB + insert_event.
- src/parousia/temporal/ingest.py — TemporalIngest.parse_ics (inbound .ics -> events).
- tests/test_email_ics.py, tests/test_mcp_temporal.py — test coverage.

## Background (the bug)

send_email(ics=...) sends a multipart/alternative invite (text/calendar +
application/ics). The event is only ever created on the RECIPIENT side, when
their inbox ingests the calendar part. The SENDER's own calendar never gets
the event, and send_email returns only message_id. So an invite is a
fire-and-forget side effect the sender cannot cancel or verify — the
"stranded invite" trap reported by an operator.

## The task

Make send_email(ics=...) ALSO create the event on the SENDER's calendar and
return its event_id alongside message_id.

1. In the send_email MCP handler, when `ics` is present:
   - Parse the VEVENT through the EXISTING TemporalIngest.parse_ics path
     (reuse it — do NOT re-implement iCalendar parsing), targeting the
     SENDER's agent_id (the authenticated account).
   - Collect the created event_id(s).
2. Add `event_id` to the send_email response (with `sent` and `message_id`).
   When no `ics` is set, omit it (or return null — your call, but be
   consistent and document it).
3. Leave the email send path (MP-17) and the recipient-side ingest unchanged.

## [DONE] gate — every item

- send_email(ics=...) returns {sent, message_id, event_id}.
- The event appears in the SENDER's temporal DB (status confirmed), with a
  documented source marker.
- The sender can cancel it via cancel_event(event_id).
- send_email WITHOUT ics still returns {sent, message_id} and no event_id.
- A new test in tests/test_email_ics.py covers: ics -> event_id returned,
  event in the sender's DB, cancelable; and the no-ics path is unchanged.
- `cargo test` passes (at least the guard + temporal tests).

## Dependencies

None. Reuse TemporalIngest + TemporalDB.

## Commit convention

fix(email): send_email(ics) schedules the sender-side event and returns event_id
