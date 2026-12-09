"""Opslag van het indexeronderhoud: ``MemoryStore`` (tests, zonder database) en ``DbStore`` (PostgreSQL, migratie
0760). Beide geven losse kopieën terug; wijzigen gaat alleen via ``save_*``/``add_*``/``put_mark``."""

from __future__ import annotations

import copy
from typing import Any

from mso.db import Database, get_db, jsonb

STATE_DEFAULT: dict[str, Any] = {
    "manual_override": False, "override_reason": "", "override_by": None, "status": "normaal", "spared_until": None,
    "next_retest_at": None, "ok_retests": 0, "priority": None, "expected_enabled": None, "last_change_at": None,
    "changes": [],
}
ACTION_DEFAULT: dict[str, Any] = {
    "cycle_id": None, "slug": "", "kind": "", "risk": "", "mode": "", "status": "", "reason": "", "evidence": {},
    "change": {}, "snapshot": {}, "rollback_status": "niet_mogelijk", "rollback_reason": None, "rolled_back_by": None,
    "rolled_back_at": None, "evaluate_after": None, "outcome": None, "actor": "", "decided_by": None, "error": None,
    "created_at": None,
}
JSON_COLS = frozenset({"changes", "evidence", "change", "snapshot", "summary"})
CYCLE_COLS = ("trigger", "actor", "mode", "started_at", "finished_at", "summary")


def new_state(slug: str) -> dict[str, Any]:
    return {"slug": slug, **copy.deepcopy(STATE_DEFAULT)}


class MemoryStore:
    def __init__(self) -> None:
        self._states: dict[str, dict[str, Any]] = {}
        self._actions: dict[int, dict[str, Any]] = {}
        self._marks: dict[str, dict[str, Any]] = {}
        self._cycles: list[dict[str, Any]] = []

    def state(self, slug: str) -> dict[str, Any]:
        return copy.deepcopy(self._states.get(slug)) or new_state(slug)

    def states(self) -> list[dict[str, Any]]:
        return copy.deepcopy(list(self._states.values()))

    def save_state(self, st: dict[str, Any]) -> None:
        self._states[st["slug"]] = copy.deepcopy(st)

    def add_action(self, action: dict[str, Any]) -> dict[str, Any]:
        row = {"id": len(self._actions) + 1, **copy.deepcopy(ACTION_DEFAULT), **copy.deepcopy(action)}
        self._actions[row["id"]] = row
        return copy.deepcopy(row)

    def save_action(self, action: dict[str, Any]) -> None:
        self._actions[action["id"]] = copy.deepcopy(action)

    def action(self, action_id: int) -> dict[str, Any] | None:
        return copy.deepcopy(self._actions.get(action_id))

    def actions(self, limit: int = 100, statuses: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        rows = [a for a in reversed(self._actions.values()) if statuses is None or a["status"] in statuses]
        return copy.deepcopy(rows[:limit])

    def marks(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._marks)

    def put_mark(self, item_id: str, mark: dict[str, Any]) -> None:
        self._marks[item_id] = copy.deepcopy(mark)

    def add_cycle(self, cycle: dict[str, Any]) -> dict[str, Any]:
        row = {"id": len(self._cycles) + 1, **copy.deepcopy(cycle)}
        self._cycles.append(row)
        return copy.deepcopy(row)

    def last_cycle(self) -> dict[str, Any] | None:
        return copy.deepcopy(self._cycles[-1]) if self._cycles else None


def _args(row: dict[str, Any], cols: tuple[str, ...]) -> list[Any]:
    return [jsonb(row[c]) if c in JSON_COLS else row[c] for c in cols]


class DbStore:
    def __init__(self, db: Database | None = None) -> None:
        self._db = db

    @property
    def db(self) -> Database:
        return self._db or get_db()

    def state(self, slug: str) -> dict[str, Any]:
        return self.db.fetchone("SELECT * FROM indexer_autopilot_state WHERE slug=%s", (slug,)) or new_state(slug)

    def states(self) -> list[dict[str, Any]]:
        return self.db.fetchall("SELECT * FROM indexer_autopilot_state ORDER BY slug")

    def save_state(self, st: dict[str, Any]) -> None:
        cols = ("slug", *STATE_DEFAULT)
        self.db.execute(
            f"INSERT INTO indexer_autopilot_state({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))}) "
            f"ON CONFLICT (slug) DO UPDATE SET {','.join(f'{c}=EXCLUDED.{c}' for c in STATE_DEFAULT)}, "
            "updated_at=now()", _args(st, cols))

    def add_action(self, action: dict[str, Any]) -> dict[str, Any]:
        cols = tuple(ACTION_DEFAULT)
        row = self.db.fetchone(
            f"INSERT INTO indexer_autopilot_actions({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))}) "
            "RETURNING *", _args({**ACTION_DEFAULT, **action}, cols))
        assert row is not None
        return row

    def save_action(self, action: dict[str, Any]) -> None:
        cols = tuple(ACTION_DEFAULT)
        self.db.execute(f"UPDATE indexer_autopilot_actions SET {','.join(f'{c}=%s' for c in cols)}, updated_at=now() "
                        "WHERE id=%s", [*_args(action, cols), action["id"]])

    def action(self, action_id: int) -> dict[str, Any] | None:
        return self.db.fetchone("SELECT * FROM indexer_autopilot_actions WHERE id=%s", (action_id,))

    def actions(self, limit: int = 100, statuses: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        return self.db.fetchall(
            "SELECT * FROM indexer_autopilot_actions WHERE (%s::text[] IS NULL OR status = ANY(%s::text[])) "
            "ORDER BY id DESC LIMIT %s", (list(statuses) if statuses else None, list(statuses or ()), limit))

    def marks(self) -> dict[str, dict[str, Any]]:
        return {r["item_id"]: r for r in self.db.fetchall("SELECT * FROM indexer_autopilot_inbox")}

    def put_mark(self, item_id: str, mark: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO indexer_autopilot_inbox(item_id,status,snooze_until,decided_by) VALUES (%s,%s,%s,%s) "
            "ON CONFLICT (item_id) DO UPDATE SET status=EXCLUDED.status, snooze_until=EXCLUDED.snooze_until, "
            "decided_by=EXCLUDED.decided_by, updated_at=now()",
            (item_id, mark["status"], mark.get("snooze_until"), mark["decided_by"]))

    def add_cycle(self, cycle: dict[str, Any]) -> dict[str, Any]:
        row = self.db.fetchone(
            f"INSERT INTO indexer_autopilot_cycles({','.join(CYCLE_COLS)}) VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
            _args(cycle, CYCLE_COLS))
        assert row is not None
        return row

    def last_cycle(self) -> dict[str, Any] | None:
        return self.db.fetchone("SELECT * FROM indexer_autopilot_cycles ORDER BY id DESC LIMIT 1")
