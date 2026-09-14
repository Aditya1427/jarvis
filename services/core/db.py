"""SQLite persistence layer (blueprint §19 "Minimum Data Models", v0.1 subset).

Teaching notes
--------------
* SQLite is a single file database — perfect for one-server deployments and
  the blueprint's explicit "SQLite first; PostgreSQL later" guidance.
* WAL journal mode allows readers and the writer to work concurrently, which
  matters once the dashboard polls while chat writes.
* We open a short-lived connection per operation. Boring, but immune to the
  classic "SQLite objects created in a thread can only be used in that thread"
  bug in async apps.
* Tables implemented now: sessions, messages, notes, events (audit trail).
  Later versions add memory_items, devices, tool_calls, approval_requests,
  policy_decisions — the schema is designed so those slot in cleanly.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id     TEXT PRIMARY KEY,
    created_at     TEXT NOT NULL,
    last_active_at TEXT NOT NULL,
    client_info    TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id   TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system', 'error')),
    content    TEXT NOT NULL,
    model      TEXT,
    latency_ms INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);

CREATE TABLE IF NOT EXISTS notes (
    note_id    TEXT PRIMARY KEY,
    text       TEXT NOT NULL,
    tags       TEXT NOT NULL DEFAULT '',
    source     TEXT NOT NULL DEFAULT 'api',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS service_state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    text       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id   TEXT,
    event_type TEXT NOT NULL,
    detail     TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type, id);

-- v0.4 tool gateway (blueprint §19): what ran, and why it was allowed.
CREATE TABLE IF NOT EXISTS tool_calls (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id       TEXT,
    tool_name      TEXT NOT NULL,
    input_json     TEXT NOT NULL,
    dry_run        INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL,  -- ok | dry_run | denied | error
    result_summary TEXT,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_calls_name ON tool_calls(tool_name, id);

CREATE TABLE IF NOT EXISTS policy_decisions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id       TEXT,
    capability_id  TEXT NOT NULL,
    decision       TEXT NOT NULL,  -- allow | block | deny
    reason         TEXT,
    policy_version INTEGER,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_policy_decisions_cap ON policy_decisions(capability_id, id);

-- v0.4 beat 2: human confirmations, with an expiry clock (blueprint §19).
CREATE TABLE IF NOT EXISTS approval_requests (
    approval_id  TEXT PRIMARY KEY,
    trace_id     TEXT,
    tool_name    TEXT NOT NULL,
    input_json   TEXT NOT NULL,
    risk         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',
    requested_at TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    decided_at   TEXT,
    decided_by   TEXT,
    consumed_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approval_requests(status, requested_at);
"""


def now_utc() -> str:
    """One timestamp format everywhere: UTC ISO-8601, second precision."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_TASK_COLS = ("SELECT task_id, text, status, created_at, updated_at FROM tasks")


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # -- plumbing ----------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init_schema(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.executescript(SCHEMA)

    def health_check(self) -> bool:
        try:
            with closing(self._connect()) as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    # -- sessions ----------------------------------------------------------
    def create_session(self, session_id: str, client_info: str | None = None) -> None:
        now = now_utc()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO sessions (session_id, created_at, last_active_at, client_info)"
                " VALUES (?, ?, ?, ?)",
                (session_id, now, now, client_info),
            )

    def session_exists(self, session_id: str) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        return row is not None

    def touch_session(self, session_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE sessions SET last_active_at = ? WHERE session_id = ?",
                (now_utc(), session_id),
            )

    # -- messages ----------------------------------------------------------
    def add_message(
        self,
        trace_id: str,
        session_id: str,
        role: str,
        content: str,
        model: str | None = None,
        latency_ms: int | None = None,
    ) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO messages (trace_id, session_id, role, content, model, latency_ms, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (trace_id, session_id, role, content, model, latency_ms, now_utc()),
            )

    def get_messages(self, session_id: str, limit: int = 200) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, trace_id, role, content, model, latency_ms, created_at"
                " FROM messages WHERE session_id = ? ORDER BY id ASC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_recent_history(self, session_id: str, limit: int = 10) -> list[tuple[str, str]]:
        """Last ``limit`` user/assistant turns, oldest first, as (role, content)."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT role, content FROM messages"
                " WHERE session_id = ? AND role IN ('user', 'assistant')"
                " ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [(r["role"], r["content"]) for r in reversed(rows)]

    # -- notes ---------------------------------------------------------------
    def create_note(self, note_id: str, text: str, tags: str, source: str = "api") -> None:
        now = now_utc()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO notes (note_id, text, tags, source, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (note_id, text, tags, source, now, now),
            )

    @staticmethod
    def _note_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["tags"] = [t for t in d["tags"].split(",") if t]
        return d

    def get_note(self, note_id: str) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT note_id, text, tags, source, created_at, updated_at FROM notes"
                " WHERE note_id = ?",
                (note_id,),
            ).fetchone()
        return self._note_dict(row) if row else None

    def search_notes(self, query: str, limit: int = 20) -> list[dict]:
        like = f"%{query}%"
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT note_id, text, tags, source, created_at, updated_at FROM notes"
                " WHERE text LIKE ? OR tags LIKE ? ORDER BY updated_at DESC LIMIT ?",
                (like, like, limit),
            ).fetchall()
        return [self._note_dict(r) for r in rows]

    def list_notes(self, limit: int = 20) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT note_id, text, tags, source, created_at, updated_at FROM notes"
                " ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._note_dict(r) for r in rows]

    def delete_note(self, note_id: str) -> bool:
        """Revoke one memory, permanently. True if a row was actually removed.

        Deletion is real, not soft (blueprint §7: consent & retention). The
        evidence seam reads this same table, so a deleted note can never be
        surfaced again — memory you cannot revoke is a liability.
        """
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("DELETE FROM notes WHERE note_id = ?", (note_id,))
            return cur.rowcount > 0

    # -- v0.5 beat 3: project tasks -------------------------------------------
    def add_task(self, text: str) -> dict:
        now = now_utc()
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "INSERT INTO tasks (text, status, created_at, updated_at)"
                " VALUES (?, 'open', ?, ?)", (text, now, now))
            row = conn.execute(_TASK_COLS + " WHERE task_id = ?",
                               (cur.lastrowid,)).fetchone()
        return dict(row)

    def get_task(self, task_id: int) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute(_TASK_COLS + " WHERE task_id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def list_tasks(self, status: str | None = None, limit: int = 50) -> list[dict]:
        with closing(self._connect()) as conn:
            if status:
                rows = conn.execute(
                    _TASK_COLS + " WHERE status = ? ORDER BY task_id DESC LIMIT ?",
                    (status, limit)).fetchall()
            else:
                rows = conn.execute(
                    _TASK_COLS + " ORDER BY task_id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def set_task_status(self, task_id: int, status: str) -> dict | None:
        """Flip open<->done. Returns the updated row, or None if unknown id.

        Done is reversible (PATCH back to open) — that reversibility is why
        the task tools sit in the LOW risk band while files.write does not.
        """
        now = now_utc()
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE task_id = ?",
                (status, now, task_id))
            if cur.rowcount == 0:
                return None
            row = conn.execute(_TASK_COLS + " WHERE task_id = ?", (task_id,)).fetchone()
        return dict(row)

    def delete_task(self, task_id: int) -> bool:
        """Hard delete — the undo path for tasks.add."""
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))
            return cur.rowcount > 0

    # -- v0.5.1 H1: persistent service state ----------------------------------
    def get_state(self, key: str) -> str | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT value FROM service_state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_state(self, key: str, value: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO service_state (key, value, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                " updated_at = excluded.updated_at",
                (key, value, now_utc()))

    def get_kill_switch(self) -> bool | None:
        """The persisted kill-switch truth. None = virgin database (the .env
        default seeds it); any DB error propagates so callers can fail closed."""
        raw = self.get_state("kill_switch_paused")
        return None if raw is None else raw == "1"

    # -- v0.4 tool gateway audit ---------------------------------------------
    def record_tool_call(
        self,
        trace_id: str | None,
        tool_name: str,
        input_json: str,
        dry_run: int,
        status: str,
        result_summary: str,
    ) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO tool_calls"
                " (trace_id, tool_name, input_json, dry_run, status, result_summary, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (trace_id, tool_name, input_json, int(dry_run), status, result_summary, now_utc()),
            )

    def recent_tool_calls(self, limit: int = 50) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, trace_id, tool_name, input_json, dry_run, status,"
                " result_summary, created_at FROM tool_calls ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_policy_decision(
        self,
        trace_id: str | None,
        capability_id: str,
        decision: str,
        reason: str | None,
        policy_version: int | None,
    ) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO policy_decisions"
                " (trace_id, capability_id, decision, reason, policy_version, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (trace_id, capability_id, decision, reason, policy_version, now_utc()),
            )

    def recent_policy_decisions(self, limit: int = 50) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, trace_id, capability_id, decision, reason, policy_version,"
                " created_at FROM policy_decisions ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # -- v0.4 approval requests ------------------------------------------------
    def create_approval(
        self,
        approval_id: str,
        trace_id: str | None,
        tool_name: str,
        input_json: str,
        risk: str,
        expires_at: str,
    ) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO approval_requests"
                " (approval_id, trace_id, tool_name, input_json, risk, status,"
                " requested_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                (approval_id, trace_id, tool_name, input_json, risk, now_utc(), expires_at),
            )

    def get_approval(self, approval_id: str) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT approval_id, trace_id, tool_name, input_json, risk, status,"
                " requested_at, expires_at, decided_at, decided_by, consumed_at"
                " FROM approval_requests WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        return dict(row) if row else None

    def set_approval_status(
        self,
        approval_id: str,
        status: str,
        decided_by: str | None = None,
    ) -> bool:
        decided_at = now_utc() if status in ("approved", "denied") else None
        consumed_at = now_utc() if status == "consumed" else None
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "UPDATE approval_requests SET status = ?, decided_at = COALESCE(?, decided_at),"
                " decided_by = COALESCE(?, decided_by), consumed_at = COALESCE(?, consumed_at)"
                " WHERE approval_id = ?",
                (status, decided_at, decided_by, consumed_at, approval_id),
            )
            return cur.rowcount > 0

    def list_approvals(self, status: str | None = None, limit: int = 50) -> list[dict]:
        with closing(self._connect()) as conn:
            if status:
                rows = conn.execute(
                    "SELECT approval_id, trace_id, tool_name, input_json, risk, status,"
                    " requested_at, expires_at, decided_at, decided_by, consumed_at"
                    " FROM approval_requests WHERE status = ? ORDER BY rowid DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT approval_id, trace_id, tool_name, input_json, risk, status,"
                    " requested_at, expires_at, decided_at, decided_by, consumed_at"
                    " FROM approval_requests ORDER BY rowid DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    # -- audit events ----------------------------------------------------------
    def record_event(self, trace_id: str | None, event_type: str, detail: dict | None = None) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO events (trace_id, event_type, detail, created_at)"
                " VALUES (?, ?, ?, ?)",
                (trace_id, event_type, json.dumps(detail or {}, default=str), now_utc()),
            )

    def recent_events(self, limit: int = 50) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, trace_id, event_type, detail, created_at FROM events"
                " ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["detail"] = json.loads(d["detail"] or "{}")
            except json.JSONDecodeError:
                pass
            out.append(d)
        return out
