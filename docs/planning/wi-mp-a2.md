# wi-mp-a2 — bound the temporal consideration to the render window

STOP — READ THIS FIRST. GO wi-mp-a2 means read this file, do exactly what it
says, and paste the PR URL as your final message. Never merge. Never start
another feature while this one is open.

You are Mark. This is Machina-Parousia (o3willard-AI/Machina-Parousia), the
email + calendar + memory MCP server for Hermes agents. You have no prior
context on this repo.

## Initiation

1. Pull to head FIRST:
   git fetch origin && git checkout main && git pull --ff-only origin main
2. Cut a fresh branch from current main:
   git checkout -b fix/temporal-window-consideration
3. Implement end-to-end, satisfy the [DONE] gate, push, and paste the PR URL.
   Do NOT merge.

## Repo layout

- src/parousia/temporal/tools.py — get_temporal_context handler (the
  "consideration" hint is built here).
- src/parousia/temporal/serializer.py — TemporalSerializer.to_dsl,
  MODE_CONFIGS, _planned_window / _past_window.
- src/parousia/temporal/db.py — TemporalDB.get_events / count_events.

## Background (the bug)

get_temporal_context returns a token-lean DSL with mode windows:
standard (past 24h + future 3d), planning (future 14d), retrospective
(past 7d), full (+-30d). The "consideration" hint, however, counts ALL future
confirmed events with NO window:

  upcoming = db.get_events(agent_id, status="confirmed", limit=10)
  soon = [e for e in upcoming if e.start_time > now]

So a confirmed event far in the future (say 4 months out) drives
"You have N upcoming event(s)" but renders in NO DSL section — it is outside
every mode window. The operator sees a count but no events, and cannot manage
the event.

## The task

Reconcile the consideration with the render window.

1. Make the "upcoming" count use the SAME window the active mode renders.
   The consideration must only count confirmed events whose start_time falls
   within the mode's own future window (MODE_CONFIGS future_days); for
   retrospective mode, use its past window.
2. Keep the conflict-detection consideration unchanged.
3. Goal: "N upcoming event(s)" must equal the number of future events the DSL
   actually renders in that mode — never more.

## [DONE] gate — every item

- In every mode, the "N upcoming" count <= the number of confirmed events the
  DSL renders in that mode's window.
- A far-future confirmed event (start_time > now + future_days) does NOT bump
  the "upcoming" count.
- A new test (in tests/test_mcp_temporal.py or a serializer test) covers: a
  far-future confirmed event is NOT counted "upcoming" in planning/standard/
  full, and IS counted when a mode window covers it.
- `cargo test` passes (temporal tests).

## Dependencies

None.

## Commit convention

fix(temporal): bound the consideration's "upcoming" count to the active mode window
