STOP — READ THIS FIRST. GO wi-mp-47 means read this file, do exactly what it
says, and paste the PR URL as your final message. Never merge. Never start
another feature while this one is open.

You are Mike. This is Machina-Parousia (o3willard-AI/Machina-Parousia), the
email + calendar + memory MCP server that gives Hermes agents their own
mailbox, calendar, and semantic memory. You have no prior context on this repo.

## Initiation

1. Pull to head FIRST:
   git fetch origin && git checkout main && git pull --ff-only origin main
2. Cut a fresh branch from current main:
   git checkout -b fix/message-id-disambiguation
3. Implement end-to-end, satisfy the [DONE] gate, push, and paste the PR URL.
   Do NOT merge.

## Repo layout

- src/parousia/guard/mcp_server.py — MCP tool schemas + handlers (send_email,
  read_message, mark_read, archive, delete, check_inbox).
- src/parousia/inbox/inbox_store.py — inbox_messages table + store methods.
- src/parousia/temporal/tools.py — temporal tool schemas + dispatch.
- src/parousia/temporal/db.py — TemporalDB (get_events, insert_event, ...).
- tests/ — pytest suite.

Test command: python -m pytest tests/ -q   (Python project).

## Dependencies

No new dependency.

## Background (the trap)

The identifier `message_id` means two different things:

1. send_email RETURNS `message_id` = the RFC822 Message-ID of the OUTBOUND
   message (email.utils.make_msgid), e.g. "<12345.abc@machinaparousia.ai>".
2. read_message / mark_read / archive / delete take a `message_id` PARAM that
   is actually the INBOX UUID (inbox_messages.id, a uuid4 hex) — their store
   methods do `WHERE id = ?`.
3. check_inbox returns that same UUID under the field name `id`.

So a caller that sends an email and tries to read it back with the returned
id fails: it is an RFC822 header, not an inbox row (outbound mail is not
stored in the inbox). The inbox UUID is called `message_id` in some tools and
`id` in others.

## The task

1. In mcp_server.py, rename the inbox tools' PARAM from `message_id` to `id`
   in read_message, mark_read, archive, delete — BOTH the inputSchema and the
   handler code that reads arguments. This aligns the param name with the
   `id` field check_inbox returns.
2. Keep send_email's `message_id` RETURN as-is, but update its schema
   description to say it is the RFC822 Message-ID of the sent message, NOT an
   inbox id, and that outbound mail is not stored in the inbox.
3. Update docs/capabilities/email.md to state the distinction explicitly.
4. Do NOT rename send_email's return, and do NOT add sent-mail storage.

## [DONE] gate — every item

- read_message / mark_read / archive / delete accept `id` (not `message_id`)
  in both schema and handler; their behaviour is otherwise unchanged.
- check_inbox's returned `id` now passes directly to read_message(id=...) —
  round trip works end to end.
- send_email still returns `message_id`, with the RFC822 caveat in its schema.
- docs/capabilities/email.md documents the distinction.
- `python -m pytest tests/ -q` passes (update any test that used the old
  `message_id` param name).

## Commit convention

fix(inbox): rename inbox tools' message_id param to id; document send_email RFC822 id
