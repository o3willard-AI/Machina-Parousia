STOP — READ THIS FIRST. GO wi-mp-48 means read this file, do exactly what it
says, and paste the PR URL as your final message. Never merge. Never start
another feature while this one is open.

You are Mark. This is Machina-Parousia (o3willard-AI/Machina-Parousia), the
email + calendar + memory MCP server that gives Hermes agents their own
mailbox, calendar, and semantic memory. You have no prior context on this repo.

## Initiation

1. Pull to head FIRST:
   git fetch origin && git checkout main && git pull --ff-only origin main
2. Cut a fresh branch from current main:
   git checkout -b feat/list-events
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

## Background (the gap)

The temporal surface has no tool to list events by id. get_temporal_context
returns a token-lean DSL bounded by the mode window, so a far-future event
(a far-out invite) is never surfaced — the id exists in the DB but the
operator cannot discover or cancel it. TemporalDB.get_events already supports
an unbounded query (both start_range and end_range are optional; omitted, it
returns ALL of an agent's events ordered by start_time) — no MCP tool exposes
it.

## The task

1. Add `list_events_schema()` in src/parousia/temporal/tools.py:
   - optional `status` filter (confirmed / cancelled / completed),
   - optional `limit` (default 100, cap 500).
2. Add `_handle_list_events(args, agent_id)`:
   - self.db.get_events(agent_id, status=status, limit=limit) with NO time
     range, so far-future AND past events are all returned;
   - render each event with its SHORT id (e1, not agent:e1) — the exact form
     cancel_event accepts — plus title, start_time, end_time, status, source.
3. Register `list_events` in `dispatch` and add the schema to
   ALL_TEMPORAL_SCHEMAS.
4. Update docs/capabilities/temporal.md to mention list_events.

## [DONE] gate — every item

- list_events appears in the tool list (dispatch + ALL_TEMPORAL_SCHEMAS).
- list_events() returns all the agent's events with short ids (e1 form) plus
  title/start_time/end_time/status/source.
- A far-future event (start_time months out) IS listed (no window).
- The short id returned is accepted by cancel_event (round trip cancels it).
- optional `status` filter narrows correctly; `limit` is capped at 500.
- New tests in tests/test_mcp_temporal.py cover the above;
  `python -m pytest tests/ -q` passes.

## Commit convention

feat(temporal): add list_events tool for unbounded calendar introspection
