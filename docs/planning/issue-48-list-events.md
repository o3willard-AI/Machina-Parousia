# Issue #48 — `list_events` tool for calendar introspection

## Classification
**Feature** (discoverability gap). The temporal surface has no tool to list
events by id, so an event outside `get_temporal_context`'s mode window (a
far-future invite) cannot be discovered or cancelled via the API — the id
exists in the DB but is never surfaced.

## Root cause (verified against source)
`get_events` already supports an unbounded query (both `start_range` and
`end_range` are optional — omitted, it returns ALL the agent's events,
ordered by `start_time`), but no MCP tool exposes it. The only event reader,
`get_temporal_context`, renders a token-lean DSL bounded by the mode window.

## Fix design (small, additive)
1. Add `list_events_schema()` in `src/parousia/temporal/tools.py`:
   - optional `status` filter (`confirmed` / `cancelled` / `completed`),
   - optional `limit` (default 100, cap 500).
2. Add `_handle_list_events(args, agent_id)`:
   - `self.db.get_events(agent_id, status=status, limit=limit)` with NO time
     range, so far-future AND past events are all returned;
   - render each event with its **short id** (`e1`, not `agent:e1`) — the
     exact form `cancel_event` accepts and the DSL shows as `[id:...]` — plus
     `title`, `start_time`, `end_time`, `status`, `source`.
3. Register in `dispatch` and `ALL_TEMPORAL_SCHEMAS`.

## Key decision
Return the **short id** (`e1`). `cancel_event` already reconstructs
`<agent>:<short>` from it, and it is the same id the DSL renders, so the
operator can read a row here and cancel it directly.

## Shape
- Files: `src/parousia/temporal/tools.py` (schema + handler + dispatch +
  `ALL_TEMPORAL_SCHEMAS`), `docs/capabilities/temporal.md`, `tests/`.
- New dependency: none. Schema change: one new tool.
- Risk: LOW — additive tool, no change to existing handlers.
