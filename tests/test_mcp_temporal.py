"""Tests for MCP temporal tools."""

import json
import re
from datetime import datetime, timedelta, timezone

import pytest
from unittest.mock import MagicMock

from parousia.config import ParousiaConfig
from parousia.temporal.db import TemporalDB
from parousia.temporal.tools import (
    ALL_TEMPORAL_SCHEMAS,
    TemporalToolHandlers,
)

# MP-18: future-anchored test timestamps. The conflict logic filters to
# future events only (start_range = now), so conflict tests must seed
# events genuinely in the future. The anchor is frozen once per module
# load so every _t() call in a test shares one date (no midnight straddle).
_NOW = datetime.now(timezone.utc)


def _t(days_from_now: int, hour: int, minute: int = 0) -> str:
    """ISO timestamp N days out at the given clock time (date shifts, time preserved)."""
    return (_NOW + timedelta(days=days_from_now)).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    ).isoformat()


class TestTemporalToolSchemas:
    """Verify all 5 temporal tool schemas are present and valid."""

    def test_all_seven_schemas_present(self):
        names = [s["name"] for s in ALL_TEMPORAL_SCHEMAS]
        assert "get_temporal_context" in names
        assert "schedule_event" in names
        assert "cancel_event" in names
        assert "set_timer_alarm" in names
        assert "nominate_milestone" in names
        assert "resolve_conflicts" in names
        assert "list_events" in names

    def test_list_events_schema_shape(self):
        """MP-48: both filters optional, limit capped at 500 and defaulted."""
        schema = next(s for s in ALL_TEMPORAL_SCHEMAS if s["name"] == "list_events")
        props = schema["inputSchema"]["properties"]
        assert set(props) == {"status", "limit"}
        assert schema["inputSchema"].get("required", []) == []
        assert props["status"]["enum"] == ["confirmed", "cancelled", "completed"]
        assert props["limit"]["minimum"] == 1
        assert props["limit"]["maximum"] == 500
        assert props["limit"]["default"] == 100
        # The description has to say what makes this tool different, or a
        # reader will wonder why it exists next to get_temporal_context.
        assert "short id" in schema["description"]


    def test_get_temporal_context_schema(self):
        schema = next(s for s in ALL_TEMPORAL_SCHEMAS if s["name"] == "get_temporal_context")
        assert "inputSchema" in schema
        assert "mode" in str(schema["inputSchema"])

    def test_schedule_event_schema_has_required(self):
        schema = next(s for s in ALL_TEMPORAL_SCHEMAS if s["name"] == "schedule_event")
        required = schema["inputSchema"].get("required", [])
        assert "title" in required
        assert "start_time" in required

    def test_cancel_event_schema_has_event_id_required(self):
        schema = next(s for s in ALL_TEMPORAL_SCHEMAS if s["name"] == "cancel_event")
        assert "event_id" in schema["inputSchema"]["required"]

    def test_nominate_milestone_schema(self):
        schema = next(s for s in ALL_TEMPORAL_SCHEMAS if s["name"] == "nominate_milestone")
        required = schema["inputSchema"]["required"]
        assert "title" in required
        assert "occurred_at" in required


class TestTemporalToolHandlers:
    """Test handler implementations for all 5 temporal tools."""

    @pytest.fixture
    def config(self):
        return ParousiaConfig(domain="test.example.com")

    @pytest.fixture
    def db(self):
        db = TemporalDB(db_path=":memory:")
        db.connect()
        db.create_tables()
        yield db
        db.close()

    @pytest.fixture
    def handlers(self, config, db):
        return TemporalToolHandlers(config, db)

    @pytest.fixture
    def agent_id(self):
        return "hermes"

    # ── get_temporal_context ───────────────────────────

    def test_get_temporal_context_standard(self, handlers, db, agent_id):
        db.insert_event({"agent_id": agent_id, "title": "Test", "start_time": "2026-06-15T10:00:00"})
        result = json.loads(handlers.dispatch("get_temporal_context", {}, agent_id))
        assert "context" in result
        assert result["mode"] == "standard"
        assert "!NOW:" in result["context"]

    def test_get_temporal_context_with_mode(self, handlers, db, agent_id):
        result = json.loads(handlers.dispatch("get_temporal_context", {"mode": "planning"}, agent_id))
        assert result["mode"] == "planning"

    def test_get_temporal_context_includes_conflicts(self, handlers, db, agent_id):
        db.insert_event({"agent_id": agent_id, "title": "A", "start_time": _t(2, 10), "end_time": _t(2, 12)})
        db.insert_event({"agent_id": agent_id, "title": "B", "start_time": _t(2, 11), "end_time": _t(2, 13)})
        result = json.loads(handlers.dispatch("get_temporal_context", {}, agent_id))
        assert len(result["conflicts"]) == 1

    # ── list_events ────────────────────────────────────

    def test_list_events_is_also_in_dispatch(self, handlers, db, agent_id):
        """Schema list and dispatch registry are two separate edits.

        Registered in ALL_TEMPORAL_SCHEMAS but missing from dispatch would
        advertise the tool and fail every call; this drives the registry.
        """
        assert "list_events" in {s["name"] for s in ALL_TEMPORAL_SCHEMAS}
        result = json.loads(handlers.dispatch("list_events", {}, agent_id))
        assert "error" not in result, result
        assert result["listed"] is True

    # ── schedule_event ─────────────────────────────────

    def test_schedule_event_succeeds(self, handlers, db, agent_id):
        result = json.loads(handlers.dispatch("schedule_event", {
            "title": "Team Sync",
            "start_time": "2026-06-15T10:00:00",
        }, agent_id))
        assert result["scheduled"] is True
        assert result["event_id"] == "e1"
        assert result["title"] == "Team Sync"
        # Verify in DB
        events = db.get_events(agent_id)
        assert events[0]["title"] == "Team Sync"

    def test_schedule_event_with_end_time(self, handlers, db, agent_id):
        result = json.loads(handlers.dispatch("schedule_event", {
            "title": "Long Meeting",
            "start_time": "2026-06-15T10:00:00",
            "end_time": "2026-06-15T12:00:00",
        }, agent_id))
        assert result["scheduled"] is True
        events = db.get_events(agent_id)
        assert events[0]["end_time"] == "2026-06-15T12:00:00"

    def test_schedule_event_detects_conflicts(self, handlers, db, agent_id):
        db.insert_event({"agent_id": agent_id, "title": "Existing", "start_time": _t(2, 10), "end_time": _t(2, 12)})
        result = json.loads(handlers.dispatch("schedule_event", {
            "title": "Overlapping",
            "start_time": _t(2, 11),
        }, agent_id))
        assert len(result["conflicts"]) > 0

    # ── cancel_event ───────────────────────────────────

    def test_cancel_event_succeeds(self, handlers, db, agent_id):
        db.insert_event({"agent_id": agent_id, "title": "To Cancel", "start_time": "2026-06-15T10:00:00"})
        result = json.loads(handlers.dispatch("cancel_event", {"event_id": "e1"}, agent_id))
        assert result["cancelled"] is True
        assert result["title"] == "To Cancel"
        events = db.get_events(agent_id)
        assert events[0]["status"] == "cancelled"

    def test_cancel_event_not_found(self, handlers, db, agent_id):
        result = json.loads(handlers.dispatch("cancel_event", {"event_id": "e99"}, agent_id))
        assert result["cancelled"] is False
        assert "error" in result

    def test_cancel_event_with_full_id(self, handlers, db, agent_id):
        db.insert_event({"agent_id": agent_id, "title": "Full ID", "start_time": "2026-06-15T10:00:00"})
        result = json.loads(handlers.dispatch("cancel_event", {"event_id": "hermes:e1"}, agent_id))
        assert result["cancelled"] is True

    # ── set_timer_alarm ────────────────────────────────

    def test_set_timer_succeeds(self, handlers, db, agent_id):
        result = json.loads(handlers.dispatch("set_timer_alarm", {
            "title": "Refactor",
            "duration_minutes": 30,
        }, agent_id))
        assert result["set"] is True
        assert result["type"] == "timer"
        assert result["remaining_seconds"] > 0

    def test_set_alarm_succeeds(self, handlers, db, agent_id):
        future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        result = json.loads(handlers.dispatch("set_timer_alarm", {
            "title": "Meeting alarm",
            "trigger_at": future,
        }, agent_id))
        assert result["set"] is True
        assert result["type"] == "alarm"

    def test_set_timer_alarm_rejects_both(self, handlers, db, agent_id):
        result = json.loads(handlers.dispatch("set_timer_alarm", {
            "title": "Bad",
            "duration_minutes": 10,
            "trigger_at": "2026-06-15T10:00:00",
        }, agent_id))
        assert result["set"] is False

    def test_set_timer_alarm_rejects_neither(self, handlers, db, agent_id):
        result = json.loads(handlers.dispatch("set_timer_alarm", {
            "title": "Bad",
        }, agent_id))
        assert result["set"] is False

    # ── nominate_milestone ─────────────────────────────

    def test_nominate_milestone_succeeds(self, handlers, db, agent_id):
        result = json.loads(handlers.dispatch("nominate_milestone", {
            "title": "Shipped v1",
            "occurred_at": "2026-06-10",
            "entry_type": "shipped",
        }, agent_id))
        assert result["recorded"] is True
        assert result["journal_id"] == "j1"
        journal = db.get_journal(agent_id)
        assert journal[0]["title"] == "Shipped v1"
        assert journal[0]["entry_type"] == "shipped"

    def test_nominate_milestone_defaults(self, handlers, db, agent_id):
        result = json.loads(handlers.dispatch("nominate_milestone", {
            "title": "Default type",
            "occurred_at": "2026-06-10",
        }, agent_id))
        assert result["recorded"] is True
        journal = db.get_journal(agent_id)
        assert journal[0]["entry_type"] == "milestone"

    # ── Agent isolation ────────────────────────────────

    def test_agent_isolation_in_tools(self, handlers, db):
        """Agent A's events should not appear in Agent B's temporal context."""
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        db.insert_event({"agent_id": "hermes", "title": "H secret", "start_time": tomorrow})
        db.insert_event({"agent_id": "claude", "title": "C public", "start_time": tomorrow})

        hermes_result = json.loads(handlers.dispatch("get_temporal_context", {}, "hermes"))
        claude_result = json.loads(handlers.dispatch("get_temporal_context", {}, "claude"))

        assert "H secret" in hermes_result["context"]
        assert "C public" not in hermes_result["context"]
        assert "C public" in claude_result["context"]
        assert "H secret" not in claude_result["context"]

    # ── Unknown tool ───────────────────────────────────

    def test_unknown_tool_returns_error(self, handlers, agent_id):
        result = json.loads(handlers.dispatch("nonexistent_tool", {}, agent_id))
        assert "error" in result


class TestConflictAutoResolution:
    """Test the conflict auto-resolution logic in schedule_event and resolve_conflicts."""

    @pytest.fixture
    def config(self):
        return ParousiaConfig(domain="test.example.com")

    @pytest.fixture
    def db(self):
        db = TemporalDB(db_path=":memory:")
        db.connect()
        db.create_tables()
        yield db
        db.close()

    @pytest.fixture
    def handlers(self, config, db):
        return TemporalToolHandlers(config, db)

    @pytest.fixture
    def agent_id(self):
        return "hermes"

    # ── Basic auto_resolve in schedule_event ────────────

    def test_auto_resolve_moves_high_flex_event(self, handlers, db, agent_id):
        """Event B (high flex) overlaps with Event A (none flex) — B should move."""
        # Insert a fixed event
        db.insert_event({
            "agent_id": agent_id,
            "title": "Fixed Meeting",
            "start_time": _t(2, 10),
            "end_time": _t(2, 12),
            "flexibility": "none",
        })
        # Schedule an overlapping event (auto_resolve=True by default)
        result = json.loads(handlers.dispatch("schedule_event", {
            "title": "Flexible Chat",
            "start_time": _t(2, 11),
            "end_time": _t(2, 13),
            "flexibility": "high",
        }, agent_id))
        assert result["scheduled"] is True
        assert "resolution" in result
        assert len(result["resolution"]["resolved"]) == 1
        moved = result["resolution"]["resolved"][0]
        assert moved["moved_title"] == "Flexible Chat"
        assert moved["moved_event_id"] == "e2"
        # Moved event should start after Fixed Meeting ends (12:00)
        assert "12:00:00" in moved["new_start"] or moved["new_start"] >= _t(2, 12)

    def test_auto_resolve_moves_low_for_none(self, handlers, db, agent_id):
        """A 'low' flex event gives way to a 'none' flex event."""
        db.insert_event({
            "agent_id": agent_id,
            "title": "Immovable",
            "start_time": _t(2, 9),
            "end_time": _t(2, 10, 30),
            "flexibility": "none",
        })
        result = json.loads(handlers.dispatch("schedule_event", {
            "title": "Low Priority",
            "start_time": _t(2, 9, 30),
            "flexibility": "low",
        }, agent_id))
        assert result["scheduled"] is True
        assert "resolution" in result
        assert len(result["resolution"]["resolved"]) == 1
        assert result["resolution"]["resolved"][0]["moved_title"] == "Low Priority"

    def test_auto_resolve_high_gives_way_to_low(self, handlers, db, agent_id):
        """A 'high' flex event gives way to a 'low' flex event."""
        db.insert_event({
            "agent_id": agent_id,
            "title": "Low Flex",
            "start_time": _t(2, 14),
            "end_time": _t(2, 15),
            "flexibility": "low",
        })
        result = json.loads(handlers.dispatch("schedule_event", {
            "title": "High Flex",
            "start_time": _t(2, 14, 30),
            "flexibility": "high",
        }, agent_id))
        assert result["scheduled"] is True
        assert len(result["resolution"]["resolved"]) == 1
        assert result["resolution"]["resolved"][0]["moved_title"] == "High Flex"

    def test_auto_resolve_equal_flex_moves_shorter(self, handlers, db, agent_id):
        """Two 'high' flex events — the shorter one moves."""
        db.insert_event({
            "agent_id": agent_id,
            "title": "Long Event",
            "start_time": _t(2, 16),
            "end_time": _t(2, 18),
            "flexibility": "high",
        })
        result = json.loads(handlers.dispatch("schedule_event", {
            "title": "Short Event",
            "start_time": _t(2, 17),
            "end_time": _t(2, 17, 30),
            "flexibility": "high",
        }, agent_id))
        assert result["scheduled"] is True
        assert len(result["resolution"]["resolved"]) == 1
        assert result["resolution"]["resolved"][0]["moved_title"] == "Short Event"

    def test_auto_resolve_none_vs_none_is_unresolved(self, handlers, db, agent_id):
        """Two 'none' flex events — can't resolve automatically."""
        db.insert_event({
            "agent_id": agent_id,
            "title": "Board Meeting",
            "start_time": _t(2, 10),
            "end_time": _t(2, 12),
            "flexibility": "none",
        })
        result = json.loads(handlers.dispatch("schedule_event", {
            "title": "Shareholder Call",
            "start_time": _t(2, 11),
            "flexibility": "none",
        }, agent_id))
        assert result["scheduled"] is True
        assert len(result["resolution"]["unresolved"]) == 1
        assert len(result["resolution"]["resolved"]) == 0

    def test_auto_resolve_disabled_with_flag(self, handlers, db, agent_id):
        """auto_resolve=False should detect conflicts but not move anything."""
        db.insert_event({
            "agent_id": agent_id,
            "title": "Fixed",
            "start_time": _t(2, 10),
            "end_time": _t(2, 12),
            "flexibility": "none",
        })
        result = json.loads(handlers.dispatch("schedule_event", {
            "title": "Overlap",
            "start_time": _t(2, 11),
            "flexibility": "high",
            "auto_resolve": False,
        }, agent_id))
        assert result["scheduled"] is True
        assert len(result["conflicts"]) == 1
        assert "resolution" not in result

    # ── resolve_conflicts standalone tool ───────────────

    def test_resolve_conflicts_tool_no_conflicts(self, handlers, db, agent_id):
        """Calling resolve_conflicts on a clean calendar does nothing.

        MP-19: future-anchored so the "clean calendar" is a genuinely-future
        clean calendar — the future-only filter sees the Solo event, and the
        clean result comes from a single non-conflicting event, not from an
        empty past-filtered set."""
        db.insert_event({
            "agent_id": agent_id,
            "title": "Solo",
            "start_time": _t(2, 10),
        })
        result = json.loads(handlers.dispatch("resolve_conflicts", {}, agent_id))
        assert len(result["resolved"]) == 0
        assert len(result["unresolved"]) == 0

    def test_resolve_conflicts_tool_batch(self, handlers, db, agent_id):
        """resolve_conflicts resolves multiple pairs at once."""
        # Three events that all overlap in a chain
        db.insert_event({
            "agent_id": agent_id,
            "title": "E1",
            "start_time": _t(2, 10),
            "end_time": _t(2, 12),
            "flexibility": "none",
        })
        db.insert_event({
            "agent_id": agent_id,
            "title": "E2",
            "start_time": _t(2, 11),
            "end_time": _t(2, 11, 30),
            "flexibility": "high",
        })
        db.insert_event({
            "agent_id": agent_id,
            "title": "E3",
            "start_time": _t(2, 11, 15),
            "end_time": _t(2, 12, 30),
            "flexibility": "high",
        })
        result = json.loads(handlers.dispatch("resolve_conflicts", {}, agent_id))
        assert len(result["resolved"]) >= 2  # E2 and E3 should both move
        moved_titles = [r["moved_title"] for r in result["resolved"]]
        assert "E2" in moved_titles
        assert "E3" in moved_titles
        assert "E1" not in moved_titles

    # ── Agent isolation ─────────────────────────────────

    def test_resolve_conflicts_respects_agent_isolation(self, handlers, db):
        """Conflicts for hermes don't affect claude's events."""
        # Create conflicting events for hermes
        db.insert_event({
            "agent_id": "hermes",
            "title": "H Fixed",
            "start_time": _t(2, 10),
            "end_time": _t(2, 12),
            "flexibility": "none",
        })
        db.insert_event({
            "agent_id": "hermes",
            "title": "H Flex",
            "start_time": _t(2, 11),
            "flexibility": "high",
        })
        # Create non-conflicting events for claude
        db.insert_event({
            "agent_id": "claude",
            "title": "C Solo",
            "start_time": _t(2, 14),
        })
        result = json.loads(handlers.dispatch("resolve_conflicts", {}, "hermes"))
        assert len(result["resolved"]) == 1
        assert result["resolved"][0]["moved_title"] == "H Flex"
        # Claude's events untouched
        claude_result = json.loads(handlers.dispatch("resolve_conflicts", {}, "claude"))
        assert len(claude_result["resolved"]) == 0


# ── Finding A (slice 2): the consideration is bounded by the mode window ──
#
# Before this slice the hint counted EVERY confirmed future event with no
# window, while the DSL renders only inside the active mode's window, so an
# event outside every window (a far-future invite) produced a count with no
# event behind it and no id to act on. These tests hold the two together: the
# assertion is not just "the number looks right" but "the count equals the rows
# the DSL actually renders", which is what makes the hint honest.
#
# Mutation checks (the production deletion that reddens each test):
# * restore the unbounded count in tools.py (`get_events(status="confirmed")`,
#   no window) → the far-future test fails in all three planned modes;
# * hard-code one window in the count (e.g. always 30 days, or ignore `mode`)
#   → `test_count_tracks_the_mode_window_...` fails (a +20d event would count in
#   standard, whose DSL renders nothing);
# * count with the old query's `limit=10` → the twelve-event test fails (10 vs
#   the 12 rows the DSL renders);
# * drop the `status == "confirmed"` predicate → the cancelled/completed test
#   fails;
# * make the count use a different predicate than the section (e.g. compare the
#   ISO strings instead of parsed datetimes) → every `_check` assertion fails.


def _planned_lines(dsl: str) -> list[str]:
    """The `- ...` rows the DSL actually renders under #PLANNED_WINDOW."""
    rows, inside = [], False
    for line in dsl.splitlines():
        if line.startswith("#"):
            inside = line.startswith("#PLANNED_WINDOW")
            continue
        if inside and line.startswith("- "):
            rows.append(line)
    return rows


class TestConsiderationWindow:
    """The consideration's "upcoming" count equals what the mode renders."""

    @pytest.fixture
    def config(self):
        return ParousiaConfig(domain="test.example.com")

    @pytest.fixture
    def db(self):
        db = TemporalDB(db_path=":memory:")
        db.connect()
        db.create_tables()
        yield db
        db.close()

    @pytest.fixture
    def handlers(self, config, db):
        return TemporalToolHandlers(config, db)

    agent_id = "hermes"

    def _context(self, handlers, mode=None):
        args = {"mode": mode} if mode else {}
        return json.loads(handlers.dispatch("get_temporal_context", args, self.agent_id))

    def _derived(self, handlers, mode):
        """(count reported, rows rendered) for one mode."""
        data = self._context(handlers, mode)
        match = re.search(
            r"You have (\d+) upcoming event\(s\)", data.get("consideration", "")
        )
        return int(match.group(1)) if match else 0, _planned_lines(data["context"]), data

    def _check(self, handlers, mode):
        """The gate in one place: count == rendered rows, hence count <= them."""
        count, rows, data = self._derived(handlers, mode)
        assert count <= len(rows), (mode, count, rows, data["context"])
        assert count == len(rows), (mode, count, rows, data["context"])
        return count, rows

    def _seed(self, db, days, hour=10, title=None, status=None):
        start = (datetime.now(timezone.utc) + timedelta(days=days)).replace(
            hour=hour, minute=0, second=0, microsecond=0
        )
        return db.insert_event({
            "agent_id": self.agent_id,
            "title": title or f"Event at +{days}d",
            "start_time": start.isoformat(),
            "end_time": (start + timedelta(minutes=30)).isoformat(),
            **({"status": status} if status else {}),
        })

    def test_far_future_event_is_not_counted_in_any_mode(self, db, handlers):
        """The reported bug: a confirmed event months out drove a count while
        rendering in no section. It must now count in no mode."""
        self._seed(db, 120, title="Far-future invite")

        # Anti-vacuity: the event really is in the store, confirmed and in the
        # future, so a 0 count is the window working, not an empty database.
        stored = db.get_events(self.agent_id, limit=10)
        assert [e["title"] for e in stored] == ["Far-future invite"]
        assert stored[0]["status"] == "confirmed"

        for mode in ("standard", "planning", "full", "retrospective"):
            count, rows = self._check(handlers, mode)
            assert count == 0, (mode, count)
            assert rows == [], (mode, rows)
        # ... and it renders nowhere either, which is why it must not be counted.
        assert "#PLANNED_WINDOW" not in self._context(handlers, "full")["context"]

    def test_count_tracks_the_mode_window_for_events_inside_it(self, db, handlers):
        """One fixture, four windows: the count follows the active mode's own
        future window rather than a fixed horizon."""
        self._seed(db, 1, title="Tomorrow")
        self._seed(db, 10, title="In ten days")
        self._seed(db, 20, title="In twenty days")

        count, rows = self._check(handlers, "standard")   # 3d window
        assert count == 1 and [r for r in rows if "Tomorrow" in r], rows
        count, rows = self._check(handlers, "planning")   # 14d window
        assert count == 2, rows
        count, rows = self._check(handlers, "full")       # 30d window
        assert count == 3, rows
        count, rows = self._check(handlers, "retrospective")  # past window only
        assert count == 0 and rows == [], rows

    def test_count_matches_the_dsl_beyond_the_old_ten_event_limit(self, db, handlers):
        """The old count query capped at 10 events; the DSL renders up to 200 for
        the same window, so a capped count would under-report what renders."""
        for i in range(12):
            start = datetime.now(timezone.utc) + timedelta(hours=2 + 4 * i)
            db.insert_event({
                "agent_id": self.agent_id,
                "title": f"Slot {i}",
                "start_time": start.isoformat(),
                "end_time": (start + timedelta(minutes=30)).isoformat(),
            })

        count, rows = self._check(handlers, "standard")
        assert count == 12, (count, rows)
        assert len(rows) == 12, rows

    def test_only_confirmed_events_are_counted(self, db, handlers):
        """A cancelled or completed future event is rendered by no section, so it
        must not be counted either."""
        cancelled = self._seed(db, 1, hour=9, title="Cancelled one")
        completed = self._seed(db, 1, hour=14, title="Already done")
        db.update_event(cancelled, {"status": "cancelled"})
        db.update_event(completed, {"status": "completed"})

        stored = {e["title"]: e["status"] for e in db.get_events(self.agent_id, limit=10)}
        assert stored == {"Cancelled one": "cancelled", "Already done": "completed"}

        data = self._context(handlers, "standard")
        assert "conflict" not in data.get("consideration", ""), data  # else-branch, not vacuous
        count, rows = self._check(handlers, "standard")
        assert count == 0 and rows == [], rows

    def test_past_confirmed_event_is_not_counted_as_upcoming(self, db, handlers):
        """The other half of the bound: "upcoming" must not absorb a PAST event
        either. The past window lists only *completed* events, so a past
        confirmed event renders in no section — counting it would recreate the
        original defect in the opposite direction. The paired half proves the
        window is live (mark it completed and it does render) while the count
        still stays at 0.
        """
        self._seed(db, -1, title="Past event")

        for mode in ("standard", "planning", "full", "retrospective"):
            count, rows = self._check(handlers, mode)
            assert count == 0 and rows == [], (mode, count, rows)

        data = self._context(handlers, "full")
        # Anti-vacuity: the row is in the store, confirmed, and really renders
        # nowhere (no past section for a confirmed event).
        assert db.get_events(self.agent_id, limit=10)[0]["status"] == "confirmed"
        assert "#PAST_WINDOW" not in data["context"], data["context"]
        assert "upcoming" not in data.get("consideration", "")

        # Make it completed: the DSL now renders it, and it is still not
        # "upcoming" — pending work and past work are different counts.
        event_id = db.get_events(self.agent_id, limit=10)[0]["id"]
        db.update_event(event_id, {"status": "completed"})
        data = self._context(handlers, "full")
        assert "#PAST_WINDOW" in data["context"], data["context"]
        assert "Past event" in data["context"]
        count, rows = self._check(handlers, "full")
        assert count == 0 and rows == [], (count, rows)

    def test_conflict_consideration_is_unchanged(self, db, handlers):
        """Brief item 2: the conflict branch keeps priority and its wording."""
        start = datetime.now(timezone.utc) + timedelta(days=2)
        a = db.insert_event({
            "agent_id": self.agent_id, "title": "A",
            "start_time": start.isoformat(),
            "end_time": (start + timedelta(hours=2)).isoformat(),
        })
        db.insert_event({
            "agent_id": self.agent_id, "title": "B",
            "start_time": (start + timedelta(hours=1)).isoformat(),
            "end_time": (start + timedelta(hours=3)).isoformat(),
        })

        data = self._context(handlers, "standard")
        assert data["conflicts"], data
        assert data["consideration"] == (
            f"You have {len(data['conflicts'])} scheduling conflict(s). Review before planning."
        )

        # Once the conflict is gone the windowed count takes over — and still
        # equals what renders.
        db.update_event(a, {"status": "cancelled"})
        count, rows = self._check(handlers, "standard")
        assert count == len(rows) == 1, rows

    def test_serializer_count_agrees_with_its_own_dsl_in_every_mode(self, db):
        """Single source of truth: for every configured mode the count equals the
        rows `to_dsl` renders — the property the whole slice rests on."""
        from parousia.temporal.serializer import MODE_CONFIGS, TemporalSerializer

        self._seed(db, 2, title="Soon")
        self._seed(db, 12, title="Mid")
        self._seed(db, 25, title="Late")
        self._seed(db, 400, title="Way out")
        serializer = TemporalSerializer(db)

        rendered_total = 0
        for mode in MODE_CONFIGS:
            rows = _planned_lines(serializer.to_dsl(self.agent_id, mode))
            assert serializer.upcoming_count(self.agent_id, mode) == len(rows), mode
            rendered_total += len(rows)
        # Anti-vacuity: the fixture does render somewhere, so agreement is not
        # four zeros agreeing with four empty sections.
        assert rendered_total == 1 + 2 + 3, rendered_total
        # An unknown mode falls back the same way the DSL does.
        assert serializer.upcoming_count(self.agent_id, "bogus") == serializer.upcoming_count(
            self.agent_id, "standard"
        )


# ── MP-48 (issue #48): list_events — unbounded calendar introspection ──
#
# The gap this closes: get_temporal_context renders a mode window, so an event
# outside every window has an id that no tool will ever show. These tests pin
# the unbounded read AND the property that makes it worth having — the id it
# returns is the id cancel_event accepts.


class TestListEvents:
    """list_events: no window, short ids, filters, capped limit."""

    @pytest.fixture
    def config(self):
        return ParousiaConfig(domain="test.example.com")

    @pytest.fixture
    def db(self):
        db = TemporalDB(db_path=":memory:")
        db.connect()
        db.create_tables()
        yield db
        db.close()

    @pytest.fixture
    def handlers(self, config, db):
        return TemporalToolHandlers(config, db)

    @pytest.fixture
    def agent_id(self):
        return "hermes"

    # ── the window is genuinely gone ───────────────────

    def test_far_future_event_is_listed_though_no_mode_renders_it(
        self, handlers, db, agent_id
    ):
        """The whole point: ~8 months out, invisible in every mode, listed here."""
        start = _t(240, 9)
        db.insert_event({"agent_id": agent_id, "title": "Q4 board review", "start_time": start})

        result = json.loads(handlers.dispatch("list_events", {}, agent_id))

        assert result["listed"] is True
        assert result["count"] == 1
        assert [(e["id"], e["title"], e["start_time"]) for e in result["events"]] == [
            ("e1", "Q4 board review", start)
        ]
        # Anti-vacuity: the event really is outside every DSL window, so the
        # listing is what made it reachable rather than a mode that shows it.
        for mode in ("standard", "planning", "retrospective", "full"):
            context = json.loads(handlers.dispatch("get_temporal_context", {"mode": mode}, agent_id))["context"]
            assert "Q4 board review" not in context, mode

    def test_long_past_event_is_listed_too(self, handlers, db, agent_id):
        """Unbounded in both directions — no start_range either."""
        start = _t(-30, 14)
        db.insert_event({"agent_id": agent_id, "title": "Old kickoff", "start_time": start})

        result = json.loads(handlers.dispatch("list_events", {}, agent_id))

        assert [e["title"] for e in result["events"]] == ["Old kickoff"]
        context = json.loads(handlers.dispatch("get_temporal_context", {"mode": "standard"}, agent_id))["context"]
        assert "Old kickoff" not in context

    # ── the id is the one cancel_event takes ───────────

    def test_short_id_is_accepted_by_cancel_event(self, handlers, db, agent_id):
        """The family-A property: find an id here, cancel it with cancel_event."""
        db.insert_event({"agent_id": agent_id, "title": "Far invite", "start_time": _t(240, 9)})

        listed = json.loads(handlers.dispatch("list_events", {}, agent_id))
        event_id = listed["events"][0]["id"]

        assert re.fullmatch(r"e\d+", event_id), event_id
        assert ":" not in event_id  # the DB id is 'hermes:e1'; the short form has no prefix

        cancelled = json.loads(handlers.dispatch("cancel_event", {"event_id": event_id}, agent_id))
        assert cancelled["cancelled"] is True, cancelled
        assert cancelled["event_id"] == event_id

        # The row really moved, and the id rendered here is the row's own id.
        rows = {e["id"]: e for e in db.get_events(agent_id, limit=10)}
        assert rows[f"{agent_id}:{event_id}"]["status"] == "cancelled"

    def test_every_row_carries_id_title_times_status_source(self, handlers, db, agent_id):
        db.insert_event({
            "agent_id": agent_id,
            "title": "Standup",
            "start_time": _t(3, 9),
            "end_time": _t(3, 9, 15),
            "status": "confirmed",
            "source": "ics_import",
        })

        event = json.loads(handlers.dispatch("list_events", {}, agent_id))["events"][0]

        assert set(event) == {"id", "title", "start_time", "end_time", "status", "source"}
        assert event["title"] == "Standup"
        assert event["start_time"] == _t(3, 9)
        assert event["end_time"] == _t(3, 9, 15)
        assert event["status"] == "confirmed"
        assert event["source"] == "ics_import"
        assert event["id"] == "e1"

    # ── filters ────────────────────────────────────────

    def _seed_three_statuses(self, db, agent_id):
        for title, status in (("Confirmed one", "confirmed"), ("Cancelled one", "cancelled"),
                              ("Completed one", "completed")):
            short = db.insert_event({"agent_id": agent_id, "title": title, "start_time": _t(5, 11)})
            db.update_event(short, {"status": status})

    @pytest.mark.parametrize("status", ["confirmed", "cancelled", "completed"])
    def test_status_filter_narrows_to_exactly_that_status(self, handlers, db, agent_id, status):
        self._seed_three_statuses(db, agent_id)

        result = json.loads(handlers.dispatch("list_events", {"status": status}, agent_id))

        assert result["status_filter"] == status
        assert result["count"] == 1
        assert [e["status"] for e in result["events"]] == [status]

    def test_without_a_filter_cancelled_events_are_still_listed(self, handlers, db, agent_id):
        """Unlike the DSL (which excludes them) — this is the audit/undo view."""
        self._seed_three_statuses(db, agent_id)

        result = json.loads(handlers.dispatch("list_events", {}, agent_id))

        assert result["count"] == 3
        assert {e["status"] for e in result["events"]} == {"confirmed", "cancelled", "completed"}
        assert "status_filter" not in result

    def test_unknown_status_is_refused_rather_than_reported_as_empty(
        self, handlers, db, agent_id, monkeypatch
    ):
        """A typo must not look like an empty calendar."""
        self._seed_three_statuses(db, agent_id)
        calls = []
        real_get_events = db.get_events
        monkeypatch.setattr(db, "get_events", lambda *a, **kw: calls.append((a, kw)) or real_get_events(*a, **kw))

        result = json.loads(handlers.dispatch("list_events", {"status": "comfirmed"}, agent_id))

        assert result["listed"] is False
        assert "comfirmed" in result["error"]
        for valid in ("confirmed", "cancelled", "completed"):
            assert valid in result["error"]
        assert "events" not in result
        assert calls == [], "an invalid status must not reach the query"

    # ── limit ──────────────────────────────────────────

    @staticmethod
    def _seed_many(db, agent_id, count):
        for i in range(count):
            db.insert_event({
                "agent_id": agent_id,
                "title": f"Event {i:03d}",
                "start_time": _t(100 + i, 8),
            })

    def test_limit_defaults_to_100(self, handlers, db, agent_id):
        self._seed_many(db, agent_id, 120)

        result = json.loads(handlers.dispatch("list_events", {}, agent_id))

        assert result["limit"] == 100
        assert result["count"] == len(result["events"]) == 100

    def test_limit_is_capped_at_500(self, handlers, db, agent_id):
        self._seed_many(db, agent_id, 505)

        result = json.loads(handlers.dispatch("list_events", {"limit": 10000}, agent_id))

        assert result["limit"] == 500, "the cap is a policy, not a suggestion"
        assert result["count"] == len(result["events"]) == 500

    @pytest.mark.parametrize(
        "raw,expected",
        [
            (25, 25),
            ("25", 25),      # JSON clients send numbers as strings
            (None, 100),     # explicit null → default
            (0, 1),          # clamped up
            (-5, 1),         # clamped up
            ("abc", 100),    # unusable → default, never a crash
            (True, 1),
            (12.9, 12),
        ],
    )
    def test_limit_coercion(self, handlers, db, agent_id, raw, expected):
        self._seed_many(db, agent_id, 3)

        result = json.loads(handlers.dispatch("list_events", {"limit": raw}, agent_id))

        assert result["limit"] == expected
        assert result["count"] == min(expected, 3)

    # ── ordering and scoping ───────────────────────────

    def test_events_come_back_in_start_time_order(self, handlers, db, agent_id):
        db.insert_event({"agent_id": agent_id, "title": "Third", "start_time": _t(30, 9)})
        db.insert_event({"agent_id": agent_id, "title": "First", "start_time": _t(-10, 9)})
        db.insert_event({"agent_id": agent_id, "title": "Second", "start_time": _t(2, 9)})

        result = json.loads(handlers.dispatch("list_events", {}, agent_id))

        assert [e["title"] for e in result["events"]] == ["First", "Second", "Third"]

    def test_another_agents_events_are_not_listed(self, handlers, db, agent_id):
        db.insert_event({"agent_id": "ricky", "title": "Ricky's private hold", "start_time": _t(240, 9)})
        db.insert_event({"agent_id": agent_id, "title": "Mine", "start_time": _t(240, 10)})

        result = json.loads(handlers.dispatch("list_events", {}, agent_id))

        assert [e["title"] for e in result["events"]] == ["Mine"]
        assert "Ricky's private hold" not in json.dumps(result)


class TestListEventsThroughTheServer:
    """The wiring only a real dispatch proves.

    TestListEvents drives `handlers.dispatch` directly, so it would stay green
    if `list_events` were dropped from the dispatch registry, or if the server
    stopped spreading ALL_TEMPORAL_SCHEMAS into its tool list. This test calls
    the tool through the CallToolRequest handler _build_server registered —
    including agent scoping, which only exists on that path.
    """

    def test_list_events_is_reachable_and_scoped_to_the_calling_agent(
        self, monkeypatch, tmp_path
    ):
        import asyncio

        import fakeredis
        import mcp.types as types

        from parousia.guard import mcp_server as mcp_mod
        from parousia.temporal.db import TemporalDB as RealTemporalDB

        built = []

        def factory(*a, **kw):
            db = RealTemporalDB(str(tmp_path / "server-temporal.db"))
            built.append(db)
            return db

        monkeypatch.setattr(
            mcp_mod, "load_config", lambda: ParousiaConfig(domain="agents.test.com")
        )
        monkeypatch.setattr(
            "parousia.guard.mcp_server.redis_lib.Redis", lambda **kw: fakeredis.FakeRedis()
        )
        monkeypatch.setattr(mcp_mod, "TemporalDB", factory)
        monkeypatch.setattr(mcp_mod, "MemoryRecorder", MagicMock)

        server, _account_store = mcp_mod._build_server()
        assert built, "the server never built a temporal store"

        db = built[0]
        db.insert_event({"agent_id": "default", "title": "Reachable", "start_time": _t(240, 9)})
        db.insert_event({"agent_id": "ricky", "title": "Someone else's", "start_time": _t(240, 9)})

        async def run():
            handler = server.request_handlers[types.CallToolRequest]
            result = await handler(
                types.CallToolRequest(
                    params=types.CallToolRequestParams(name="list_events", arguments={"limit": 10})
                )
            )
            return result.root.content[0].text

        data = json.loads(asyncio.run(run()))

        assert data["listed"] is True, data
        assert [e["title"] for e in data["events"]] == ["Reachable"], data
        assert data["events"][0]["id"] == "e1"

        # The advertised tool list carries it too — an unlisted tool is
        # uncallable in practice.
        async def listed():
            handler = server.request_handlers[types.ListToolsRequest]
            result = await handler(types.ListToolsRequest())
            return [t.name for t in result.root.tools]

        assert "list_events" in asyncio.run(listed())
