# Temporal — Capability Guide

Parousia gives every agent a calendar, a journal, and scheduling intelligence. The temporal engine builds on Phase 1's email — events can come from .ics email attachments or be created directly by agents.

All temporal data is stored in SQLite at `/var/lib/parousia/temporal.db` — a **fixed path**: the MCP server opens `TemporalDB()` with no argument, so it is *not* configurable (only the account, credential, and TOTP stores are config-driven: `account_store.db_path`, `credential_store.db_path`/`key_path`, `totp_store.db_path`/`key_path`). Data is scoped per-agent via `agent_id`.

---

## Tools

### `get_temporal_context`

Returns the agent's calendar in a token-lean DSL format. Designed for LLM context windows — compact, scannable, no JSON bloat.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `mode` | ❌ | Temporal window: `standard` (default), `planning`, `retrospective`, `full` |
| `agent_id` | ❌ | Auto-detected from auth session |

**Modes:**

| Mode | Past | Future | Journal | Use case |
|------|------|--------|---------|----------|
| `standard` | 24h | 3 days | ✅ | Daily context |
| `planning` | — | 14 days | ❌ | Scheduling new events |
| `retrospective` | 7 days | — | ✅ | Weekly review |
| `full` | 30 days | 30 days | ✅ | Deep context |

**Response — `standard` mode:**
```json
{
  "context": "!NOW: 2026-06-11 W24 Thu 14:30 | DOMAIN: GENERAL_CORP\n\n#PAST_WINDOW (1d)\n- 06-10 09:00|10:00 [id:e2] Standup *DONE\n- 06-10 14:00|15:00 [id:e1] Code review PR#47 *DONE\n\n#PLANNED_WINDOW (3d)\n- 06-11 15:00|16:00 [id:e3] Deploy Parousia v0.2.0\n- 06-11 16:00|17:00 [id:e5] Architecture review\n- 06-12 10:00|11:00 [id:e4] Sprint planning\n\n#JOURNAL\n- 06-09 [j1] *milestone* MR-Krabs pipeline hardening complete\n- 06-10 [j2] *decision* Use SES for outbound until port 25 approved",
  "mode": "standard",
  "event_count": 5,
  "conflicts": [
    {
      "events": ["e3", "e5"],
      "overlap": "2026-06-11T16:00",
      "severity": "partial_overlap"
    }
  ],
  "consideration": "You have 1 scheduling conflict(s). Review before planning."
}
```

**The `consideration` count is window-aware.** Its "upcoming" count covers only
the confirmed events the active mode's window renders — the `#PLANNED_WINDOW`
rows — so the number always matches what you can see and act on. A mode with no
future part (`retrospective`) reports no upcoming count, and an event outside
every window (a far-future invite, for example) is counted in no mode.

**DSL format reference:**

| Section | Format | Example |
|---------|--------|---------|
| Header | `!NOW: YYYY-MM-DD Www DDD HH:MM \| DOMAIN: NAME` | `!NOW: 2026-06-11 W24 Thu 14:30 \| DOMAIN: GENERAL_CORP` |
| Past event | `MM-DD HH:MM\|HH:MM [id:XN] title *DONE` | `06-10 09:00\|10:00 [id:e2] Standup *DONE` |
| Upcoming event | `MM-DD HH:MM\|HH:MM [id:XN] title` | `06-12 10:00\|11:00 [id:e4] Sprint planning` |
| Journal entry | `MM-DD [jN] *type* description` | `06-10 [j2] *decision* Use SES for outbound` |
| Timer | `MM-DD HH:MM\|HH:MM [id:XN] title ⏰` | `06-11 14:45\|14:45 [id:t1] Review reminder ⏰` |

Event IDs are short (`e3`, `j2`) — use them as-is with the `cancel_event` tool.

**An event outside the active window has no id you can see.** `get_temporal_context`
renders one window, so a far-future event (a board review eight months out, an invite
that arrived long before its date) is in the database but appears in no section, and
without an id it can be neither inspected nor cancelled. Use `list_events` for that.

---

### `list_events`

List **every** event this agent owns — no time window, past and far-future alike. This is
the introspection tool: use it to find the id of an event you know exists but cannot see
in your temporal context, then hand that id to `cancel_event`.

It is also the only way to see `cancelled` events, which `get_temporal_context` excludes.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `status` | ❌ | Keep only one status: `confirmed`, `cancelled`, `completed`. Omitted: every status, cancelled included |
| `limit` | ❌ | Max events to return. Default `100`, capped at `500` |

**Request:**
```json
{
  "tool": "list_events",
  "arguments": {
    "status": "confirmed",
    "limit": 50
  }
}
```

**Response:**
```json
{
  "listed": true,
  "count": 2,
  "limit": 50,
  "status_filter": "confirmed",
  "events": [
    {
      "id": "e1",
      "title": "Deploy Parousia v0.2.0",
      "start_time": "2026-06-15T10:00:00+00:00",
      "end_time": "2026-06-15T11:00:00+00:00",
      "status": "confirmed",
      "source": "manual"
    },
    {
      "id": "e4",
      "title": "Q4 board review",
      "start_time": "2027-02-02T09:00:00+00:00",
      "end_time": null,
      "status": "confirmed",
      "source": "ics_import"
    }
  ]
}
```

Notes:

- `id` is the **short** form (`e1`) — the same id the DSL shows and `cancel_event` accepts.
- Events come back ordered by `start_time` **ascending**, oldest first.
- Timers and alarms live in the same table and are listed too, with `source`/`status` as stored.
- `limit` is clamped into `1..500`; unusable input falls back to the default rather than erroring.
- An unknown `status` is refused (`listed: false` + `error` naming the valid values) instead of
  returning an empty list, so a typo cannot read as "this agent has no events".
- Read-only: a listing is never recorded as a memory fact.

---

### `schedule_event`

Create a calendar event. Returns `{scheduled, event_id, title, conflicts}` (plus `resolution` when auto-resolve moves events). Calendar export to .ics/Google/MS Graph is a separate CLI command (`temporal export`), not this tool — to email an invite, build a VEVENT and pass it to `send_email`'s `ics` param.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `title` | ✅ | Event title |
| `start_time` | ✅ | ISO 8601 datetime |
| `end_time` | ❌ | ISO 8601 datetime (default: start + 1 hour) |
| `flexibility` | ❌ | `high` (default), `low`, or `none` |
| `auto_resolve` | ❌ | Auto-resolve time conflicts (default: `true`) |
| `stakeholders` | ❌ | Comma-separated stakeholder list |
| `metadata` | ❌ | Arbitrary key-value metadata |

**Request:**
```json
{
  "tool": "schedule_event",
  "arguments": {
    "title": "Deploy Parousia v0.2.0",
    "start_time": "2026-06-11T15:00:00Z",
    "end_time": "2026-06-11T16:00:00Z",
    "flexibility": "low"
  }
}
```

**Response (no conflicts):**
```json
{
  "scheduled": true,
  "event_id": "e6",
  "title": "Deploy Parousia v0.2.0",
  "conflicts": []
}
```

**Response (conflict auto-resolved):**
```json
{
  "scheduled": true,
  "event_id": "e6",
  "title": "Deploy Parousia v0.2.0",
  "conflicts": [
    {"events": ["e6", "e5"], "overlap": "2026-06-11T15:30", "severity": "partial_overlap"}
  ],
  "resolution": {
    "resolved": 1,
    "unresolved": 0,
    "actions": [
      "Moved e5 (flexibility=high) from 15:00-17:00 to 16:00-18:00 to accommodate e6"
    ]
  }
}
```

### `list_events`

List **every** event the agent owns — no time window. `get_temporal_context` renders
only the active mode's window, so a far-future or long-past event is invisible there;
`list_events` reads the same table unbounded, so nothing is ever undiscoverable.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `status` | ❌ | Filter by `confirmed` / `cancelled` / `completed`. Omitted: every status. |
| `limit` | ❌ | Max events to return. Default 100, capped at 500. |

**Response:**

```json
{
  "listed": true,
  "count": 2,
  "limit": 100,
  "events": [
    {"id": "e10", "title": "Board review", "start_time": "2027-04-20T15:00:00+00:00",
     "end_time": "2027-04-20T16:00:00+00:00", "status": "confirmed", "source": "ics_import"},
    {"id": "e3", "title": "Deploy Parousia v0.2.0", "start_time": "2026-06-11T15:00:00Z",
     "end_time": null, "status": "confirmed", "source": "manual"}
  ]
}
```

Events come back with their **short id** (`e10`, not `hermes:e10`) — the exact form
`cancel_event` accepts, so a row found here can be cancelled directly. An unknown
`status` returns an error (not an empty list), so a typo can't masquerade as "no events".

---

### `cancel_event`

Soft-delete an event by its short ID.

**Request:**
```json
{
  "tool": "cancel_event",
  "arguments": {
    "event_id": "e3"
  }
}
```

**Response:**
```json
{
  "cancelled": true,
  "event_id": "e3",
  "title": "Deploy Parousia v0.2.0"
}
```

Cancelled events remain in the database with `status: cancelled`. They're excluded from `get_temporal_context` output, and `list_events` with `status: "cancelled"` is how you get them back. Use short IDs — `e3` not `hermes:e3`.

---

### `set_timer_alarm`

Set a countdown timer or absolute alarm. Exactly one of `duration_minutes` or `trigger_at` must be provided.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `title` | ✅ | What the timer is for |
| `duration_minutes` | ❌ | Countdown duration (mutually exclusive with `trigger_at`) |
| `trigger_at` | ❌ | Absolute alarm time in ISO 8601 (mutually exclusive with `duration_minutes`) |

**Timer request:**
```json
{
  "tool": "set_timer_alarm",
  "arguments": {
    "title": "Check build status",
    "duration_minutes": 15
  }
}
```

**Response:**
```json
{
  "set": true,
  "alarm_id": "t3",
  "type": "timer",
  "remaining_seconds": 900
}
```

**Alarm request:**
```json
{
  "tool": "set_timer_alarm",
  "arguments": {
    "title": "Sprint review",
    "trigger_at": "2026-06-13T10:00:00Z"
  }
}
```

---

### `nominate_milestone`

Record a research finding, decision, shipped feature, or general milestone in the temporal journal.

**Parameters:**

| Param | Required | Description |
|-------|----------|-------------|
| `title` | ✅ | Milestone title |
| `occurred_at` | ✅ | ISO 8601 date or datetime when it happened |
| `entry_type` | ❌ | `milestone` (default), `research`, `decision`, or `shipped` |
| `description` | ❌ | Free-text summary |
| `tags` | ❌ | Comma-separated tags |

**Request:**
```json
{
  "tool": "nominate_milestone",
  "arguments": {
    "title": "Pipeline hardening complete — 928 tests, 5 tasks",
    "occurred_at": "2026-06-11",
    "entry_type": "shipped",
    "tags": "mr-krabs,pipeline,hardening"
  }
}
```

**Response:**
```json
{
  "recorded": true,
  "journal_id": "j5",
  "title": "Pipeline hardening complete — 928 tests, 5 tasks"
}
```

The Monthly Nomination Pulse (cron-driven) periodically prompts agents to review their journal and nominate new milestones.

---

### `resolve_conflicts`

Detect and auto-resolve scheduling conflicts across all confirmed events. Call this before planning sessions to ensure a clean calendar.

**Request:**
```json
{
  "tool": "resolve_conflicts",
  "arguments": {}
}
```

**Response:**
```json
{
  "resolved": 2,
  "unresolved": 0,
  "actions": [
    "Moved e5 (flexibility=high) from 15:00-17:00 to 16:00-18:00 to accommodate e3",
    "Moved e7 (flexibility=low) from 16:00-16:30 to 18:00-18:30 to accommodate e5"
  ]
}
```

---

## Conflict resolution rules

When `schedule_event` detects overlap (default `auto_resolve=true`), or when `resolve_conflicts` is called standalone:

1. **`flexibility='none'` events are NEVER moved** — they're immovable
2. **`high` gives way to `low`, `low` gives way to `none`** — more flexible events move
3. **Equal flexibility → move the shorter-duration event** — minimizes displacement
4. **Equal duration → move the newer event** — preserves existing commitments

The moved event slides to the slot immediately after the blocker ends, with forward collision scanning to avoid creating new conflicts. Conflicts between two `none` events are reported as `unresolved` — they require manual intervention.

---

## Calendar export

Calendar export is **not part of the MCP tools** — it is a separate CLI command:

```
parousia-guard temporal export --format ics --event-id e3 --output invite.ics
```

(`parousia-guard temporal export --help` for the full options; `--format` choices:
`ics`, `google`, `msgraph`.) To email an invite to someone, build the VEVENT and pass it to
`send_email`'s `ics` param — do not use the CLI for that.

---

## .ics email ingest

When an email arrives with a `.ics` attachment (meeting invite), the temporal ingest pipeline automatically:
1. Parses the `.ics` file
2. Extracts event details (title, time, attendees, recurrence)
3. Creates a confirmed event in the agent's temporal DB
4. Tags it with `source: ics_import`

The agent sees these in `get_temporal_context` with the source annotation. No manual event creation needed for calendar invites.

**Sending an invite schedules it for the sender too.** `send_email` with an `ics` payload runs the same VEVENT through this ingest path against the sending identity — same parse, same `source: ics_import` marker, same UID idempotency (re-sending an invite whose UID is unchanged resolves to the event that already exists instead of double-booking) — and returns the event's `event_id`, which `cancel_event` accepts to withdraw the sender's own copy. Without `ics` the response carries no `event_id`. The sender-side event is written only after the email is accepted for delivery, so an `event_id` always refers to an invite that actually went out; if the payload contains no schedulable VEVENT (no `DTSTART`), `event_id` is `null` and `event_warnings` states why.
