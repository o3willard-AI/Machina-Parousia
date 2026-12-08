"""MCP tool handler implementations for temporal tools.

get_temporal_context, list_events, schedule_event, cancel_event,
set_timer_alarm, nominate_milestone — registered on the existing MCP server
(port 8081).
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from parousia.config import ParousiaConfig
from parousia.temporal.db import TemporalDB
from parousia.temporal.serializer import TemporalSerializer, _strip_agent_id

logger = logging.getLogger("parousia.temporal.tools")

# list_events is a reader, so it never fails a call over a bad limit: unusable
# input falls back to the default, and every value is clamped into range.
DEFAULT_LIST_EVENTS_LIMIT = 100
MAX_LIST_EVENTS_LIMIT = 500
LISTABLE_STATUSES = ("confirmed", "cancelled", "completed")


# ── Tool schemas ──────────────────────────────────────


def get_temporal_context_schema() -> dict:
    return {
        "name": "get_temporal_context",
        "description": (
            "Return your current temporal context in a token-lean DSL format. "
            "Modes: 'standard' (past 24h + next 3d), 'planning' (next 14d), "
            "'retrospective' (past 7d), 'full' (past/future 30d)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["standard", "planning", "retrospective", "full"],
                    "description": "Temporal window mode. Default: 'standard'.",
                },
                "agent_id": {
                    "type": "string",
                    "description": "Agent ID. Auto-detected from session if omitted.",
                },
            },
        },
    }


def list_events_schema() -> dict:
    return {
        "name": "list_events",
        "description": (
            "List ALL of your calendar events, with no time window — including "
            "far-future and past ones that get_temporal_context never renders. "
            "Use this when you know an event exists but cannot see its id. Each "
            "event comes back with its short id (e.g. 'e3'), the form "
            "cancel_event accepts, so a row found here can be cancelled "
            "directly. Events are ordered by start_time ascending (oldest "
            "first). Timers and alarms live in the same table and are listed "
            "too."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": list(LISTABLE_STATUSES),
                    "description": (
                        "Only return events with this status. Omitted: every "
                        "status, cancelled events included."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_LIST_EVENTS_LIMIT,
                    "default": DEFAULT_LIST_EVENTS_LIMIT,
                    "description": (
                        f"Maximum number of events to return. "
                        f"Default: {DEFAULT_LIST_EVENTS_LIMIT}, "
                        f"capped at {MAX_LIST_EVENTS_LIMIT}."
                    ),
                },
            },
        },
    }


def _clamp_limit(raw: Any) -> int:
    """Coerce a client-supplied limit into [1, MAX_LIST_EVENTS_LIMIT].

    Unusable input (a string, null, a dict) yields the default rather than an
    error: this is a read-only listing, where "here is the default page" is a
    more useful answer than a message the caller has to decode.
    """
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LIST_EVENTS_LIMIT
    return max(1, min(limit, MAX_LIST_EVENTS_LIMIT))


def schedule_event_schema() -> dict:
    return {
        "name": "schedule_event",
        "description": (
            "Schedule a new calendar event. Returns {scheduled, event_id, title, "
            "conflicts}. When auto_resolve=True (default), automatically resolves time "
            "conflicts by moving flexible events. Calendar export to .ics/Google/MS "
            "Graph is a separate CLI command, not this tool — to email an invite, build "
            "a VEVENT and pass it to send_email's ics param."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Event title"},
                "start_time": {"type": "string", "description": "ISO 8601 start datetime"},
                "end_time": {"type": "string", "description": "ISO 8601 end datetime (default: start + 1h)"},
                "flexibility": {"type": "string", "enum": ["high", "low", "none"], "description": "How movable this event is. Default: 'high'."},
                "auto_resolve": {"type": "boolean", "description": "Automatically resolve time conflicts by moving flexible events. Default: true."},
                "stakeholders": {"type": "string", "description": "Comma-separated stakeholder list"},
                "metadata": {"type": "object", "description": "Arbitrary key-value metadata"},
            },
            "required": ["title", "start_time"],
        },
    }


def cancel_event_schema() -> dict:
    return {
        "name": "cancel_event",
        "description": "Cancel an event by its short ID (e.g., 'e3'). Soft-deletes — sets status to 'cancelled'.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "Short event ID (e.g., 'e3' from your temporal context)"},
            },
            "required": ["event_id"],
        },
    }


def set_timer_alarm_schema() -> dict:
    return {
        "name": "set_timer_alarm",
        "description": (
            "Set a relative timer or an absolute alarm. Must provide exactly one of "
            "'duration_minutes' (timer) or 'trigger_at' (alarm)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "What the timer/alarm is for"},
                "duration_minutes": {"type": "integer", "description": "Timer duration in minutes (mutually exclusive with trigger_at)"},
                "trigger_at": {"type": "string", "description": "Absolute alarm trigger time (ISO 8601, mutually exclusive with duration_minutes)"},
            },
            "required": ["title"],
        },
    }


def nominate_milestone_schema() -> dict:
    return {
        "name": "nominate_milestone",
        "description": "Record a research, decision, or shipped milestone in your temporal journal.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Milestone title"},
                "description": {"type": "string", "description": "Free-text summary"},
                "entry_type": {"type": "string", "enum": ["milestone", "research", "decision", "shipped"], "description": "Category. Default: 'milestone'."},
                "occurred_at": {"type": "string", "description": "ISO 8601 date or datetime when it happened"},
                "tags": {"type": "string", "description": "Comma-separated tags"},
            },
            "required": ["title", "occurred_at"],
        },
    }


def resolve_conflicts_schema() -> dict:
    return {
        "name": "resolve_conflicts",
        "description": (
            "Detect and auto-resolve scheduling conflicts. Moves flexible events "
            "to avoid overlaps — never moves flexibility='none' events. "
            "Use this before planning to ensure a clean calendar."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {
                    "type": "string",
                    "description": "Agent ID. Auto-detected from session if omitted.",
                },
            },
        },
    }


ALL_TEMPORAL_SCHEMAS = [
    get_temporal_context_schema(),
    schedule_event_schema(),
    cancel_event_schema(),
    set_timer_alarm_schema(),
    nominate_milestone_schema(),
    resolve_conflicts_schema(),
    list_events_schema(),
]


# ── Tool handler registry ─────────────────────────────


class TemporalToolHandlers:
    """Handle MCP tool invocations for temporal tools."""

    def __init__(self, config: ParousiaConfig, db: TemporalDB):
        self.config = config
        self.db = db
        self.serializer = TemporalSerializer(db)

    def dispatch(self, name: str, arguments: dict[str, Any], agent_id: str) -> str:
        """Route tool call to the correct handler and return JSON result."""
        handlers = {
            "get_temporal_context": self._handle_get_temporal_context,
            "list_events": self._handle_list_events,
            "schedule_event": self._handle_schedule_event,
            "cancel_event": self._handle_cancel_event,
            "set_timer_alarm": self._handle_set_timer_alarm,
            "nominate_milestone": self._handle_nominate_milestone,
            "resolve_conflicts": self._handle_resolve_conflicts,
        }
        handler = handlers.get(name)
        if handler is None:
            return json.dumps({"error": f"Unknown temporal tool: {name}"})
        try:
            result = handler(arguments, agent_id)
        except Exception as e:
            logger.error("temporal tool error", extra={"tool": name, "error": str(e)})
            result = {"error": str(e)}
        return json.dumps(result)

    # ── get_temporal_context ───────────────────────────

    def _handle_get_temporal_context(self, args: dict, agent_id: str) -> dict:
        mode = args.get("mode", "standard")
        dsl = self.serializer.to_dsl(agent_id, mode)
        conflicts = self.serializer.get_conflicts(agent_id)
        event_count = self.db.count_events(agent_id)

        result = {
            "context": dsl,
            "mode": mode,
            "event_count": event_count,
            "conflicts": conflicts,
        }
        # Opportunistic consideration hint
        if conflicts:
            result["consideration"] = f"You have {len(conflicts)} scheduling conflict(s). Review before planning."
        else:
            # Finding A (slice 2): the count must describe what THIS mode
            # renders. It used to count every confirmed future event with no
            # window at all, so an event outside every mode window (a
            # far-future invite, say) drove "N upcoming event(s)" while
            # appearing in no section — a count with no event behind it and no
            # id the operator could act on. Window and selection now both come
            # from the serializer, the same source the DSL sections use.
            upcoming = self.serializer.upcoming_count(agent_id, mode)
            if upcoming:
                result["consideration"] = f"You have {upcoming} upcoming event(s). Temporal context loaded."
        return result

    # ── list_events ────────────────────────────────────

    def _handle_list_events(self, args: dict, agent_id: str) -> dict:
        """List every event this agent owns — no time window at all.

        get_temporal_context renders a mode window, so an event outside every
        window (a far-future invite) is never surfaced and its id can never be
        read: the row exists but no tool exposes it, so it can be neither
        discovered nor cancelled. This handler reads the same table unbounded.

        Ids come back in the SHORT form ('e3') — what the DSL shows and what
        cancel_event accepts — via the serializer's own helper, so the codebase
        keeps one definition of "short id".
        """
        status = args.get("status") or None
        if status is not None and status not in LISTABLE_STATUSES:
            # A typo ('canclled') must not come back as an empty calendar: the
            # operator would read that as "no events". Say what was wrong.
            return {
                "listed": False,
                "error": (
                    f"Unknown status {status!r}. Valid values: "
                    f"{', '.join(LISTABLE_STATUSES)}."
                ),
            }

        limit = _clamp_limit(args.get("limit"))

        # start_range/end_range deliberately omitted: unbounded, so past and
        # far-future events are both returned.
        rows = self.db.get_events(agent_id, status=status, limit=limit)

        events = [
            {
                "id": _strip_agent_id(row["id"]),
                "title": row["title"],
                "start_time": row["start_time"],
                "end_time": row["end_time"],
                "status": row["status"],
                "source": row["source"],
            }
            for row in rows
        ]

        result: dict[str, Any] = {
            "listed": True,
            "count": len(events),
            "limit": limit,
            "events": events,
        }
        if status:
            result["status_filter"] = status
        return result

    # ── schedule_event ─────────────────────────────────

    def _handle_schedule_event(self, args: dict, agent_id: str) -> dict:
        title = args["title"]
        start_time = args["start_time"]

        # Default: start + 1 hour if no end_time
        end_time = args.get("end_time")
        if not end_time:
            try:
                st = datetime.fromisoformat(start_time.replace("Z", "+00:00"))
                end_time = (st + timedelta(hours=1)).isoformat()
            except (ValueError, TypeError):
                pass

        event = {
            "agent_id": agent_id,
            "title": title,
            "start_time": start_time,
            "end_time": end_time,
            "flexibility": args.get("flexibility", "high"),
            "stakeholders": args.get("stakeholders"),
            "metadata": args.get("metadata"),
        }

        event_id = self.db.insert_event(event)

        # Check conflicts
        conflicts = self.serializer.get_conflicts(agent_id)

        # Auto-resolve if requested (default: True)
        resolution = None
        auto_resolve = args.get("auto_resolve", True)
        if auto_resolve and conflicts:
            resolution = self.serializer.resolve_conflicts(agent_id)

        result = {
            "scheduled": True,
            "event_id": event_id.split(":", 1)[1] if ":" in event_id else event_id,
            "title": title,
            "conflicts": conflicts,
        }
        if resolution:
            result["resolution"] = resolution
        return result

    # ── cancel_event ───────────────────────────────────

    def _handle_cancel_event(self, args: dict, agent_id: str) -> dict:
        raw_id = args["event_id"]
        # Reconstruct full DB ID if short ID provided (e.g., 'e3' → 'hermes:e3')
        if ":" not in raw_id:
            full_id = f"{agent_id}:{raw_id}"
        else:
            full_id = raw_id

        # Fetch the event to get current title
        events = self.db.get_events(agent_id, limit=200)
        event = next((e for e in events if e["id"] == full_id), None)
        if not event:
            return {"cancelled": False, "error": f"Event '{raw_id}' not found"}

        self.db.update_event(full_id, {"status": "cancelled"})

        return {
            "cancelled": True,
            "event_id": raw_id.split(":", 1)[1] if ":" in raw_id else raw_id,
            "title": event["title"],
        }

    # ── set_timer_alarm ────────────────────────────────

    def _handle_set_timer_alarm(self, args: dict, agent_id: str) -> dict:
        title = args["title"]
        duration = args.get("duration_minutes")
        trigger = args.get("trigger_at")

        # Exactly one must be provided
        if duration and trigger:
            return {"set": False, "error": "Provide exactly one of 'duration_minutes' or 'trigger_at', not both."}
        if not duration and not trigger:
            return {"set": False, "error": "Provide either 'duration_minutes' (timer) or 'trigger_at' (alarm)."}

        now = datetime.now(timezone.utc)
        if duration:
            event_type = "timer"
            start_time = now.isoformat()
            trigger_time = (now + timedelta(minutes=duration)).isoformat()
            remaining = duration * 60
        else:
            event_type = "alarm"
            start_time = trigger
            trigger_time = trigger
            try:
                trigger_dt = datetime.fromisoformat(trigger.replace("Z", "+00:00"))
                remaining = max(0, int((trigger_dt - now).total_seconds()))
            except (ValueError, TypeError):
                remaining = 0

        event = {
            "agent_id": agent_id,
            "title": title,
            "start_time": start_time,
            "end_time": trigger_time,
            "event_type": event_type,
            "status": "confirmed",
            "metadata": {
                "duration_minutes": duration,
                "trigger_at": trigger,
            },
        }

        alarm_id = self.db.insert_event(event)

        return {
            "set": True,
            "alarm_id": alarm_id.split(":", 1)[1] if ":" in alarm_id else alarm_id,
            "type": event_type,
            "remaining_seconds": remaining,
        }

    # ── nominate_milestone ─────────────────────────────

    def _handle_nominate_milestone(self, args: dict, agent_id: str) -> dict:
        entry = {
            "agent_id": agent_id,
            "title": args["title"],
            "description": args.get("description"),
            "entry_type": args.get("entry_type", "milestone"),
            "occurred_at": args["occurred_at"],
            "tags": args.get("tags"),
        }

        journal_id = self.db.insert_journal(entry)

        return {
            "recorded": True,
            "journal_id": journal_id.split(":", 1)[1] if ":" in journal_id else journal_id,
            "title": args["title"],
        }

    # ── resolve_conflicts ───────────────────────────────

    def _handle_resolve_conflicts(self, args: dict, agent_id: str) -> dict:
        resolution = self.serializer.resolve_conflicts(agent_id)
        return resolution
