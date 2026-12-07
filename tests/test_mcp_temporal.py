"""Tests for MCP temporal tools."""

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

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

    def test_all_six_schemas_present(self):
        names = [s["name"] for s in ALL_TEMPORAL_SCHEMAS]
        assert "get_temporal_context" in names
        assert "schedule_event" in names
        assert "cancel_event" in names
        assert "set_timer_alarm" in names
        assert "nominate_milestone" in names
        assert "resolve_conflicts" in names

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
