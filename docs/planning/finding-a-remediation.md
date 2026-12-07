# Finding A remediation — stranded far-future invites (2026-12-07)

## Root cause
An emailed calendar invite (send_email `ics` param) ingests only on the
RECIPIENT side. Two consequences:

1. The SENDER's calendar never gets the event and `send_email` returns only
   `message_id`, so the sender cannot cancel or verify their own invite
   (fire-and-forget).
2. `get_temporal_context`'s `consideration` string counts ALL future confirmed
   events with no window, but the DSL renders only within the active mode's
   window (max 30d future). A far-future confirmed invite drives "N upcoming
   event(s)" yet renders in no section — the operator sees a count but no
   events and has no id to cancel.

Not a column mismatch — the ingest columns are correct.

## Remediation (two independent slices)

- **Slice 1** (`fix/send-email-ics-event-id`): `send_email(ics=...)` also
  schedules the event on the SENDER's calendar and returns `event_id`.
  See `wi-mp-a1.md`.
- **Slice 2** (`fix/temporal-window-consideration`): bound the consideration's
  "upcoming" count to the active mode window so it never exceeds what the DSL
  renders. See `wi-mp-a2.md`.
