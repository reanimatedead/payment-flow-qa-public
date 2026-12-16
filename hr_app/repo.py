"""SQLite storage. No authorization logic lives here: every query is a plain lookup.

Authorization decisions are made in ``authz.py`` and applied in ``service.py``, so the
tests can tell "the data layer returned it" apart from "the caller was allowed to see it".
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone

ROLES = ("admin", "hr", "manager", "employee")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
    id   TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id         TEXT PRIMARY KEY,
    tenant_id  TEXT NOT NULL REFERENCES tenants(id),
    name       TEXT NOT NULL,
    department TEXT NOT NULL DEFAULT '',
    role       TEXT NOT NULL CHECK (role IN ('admin', 'hr', 'manager', 'employee')),
    manager_id TEXT REFERENCES users(id),
    token_hash TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS evaluations (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL REFERENCES tenants(id),
    employee_id TEXT NOT NULL REFERENCES users(id),
    period      TEXT NOT NULL,
    score       INTEGER NOT NULL CHECK (score BETWEEN 1 AND 5),
    comment     TEXT NOT NULL,
    updated_by  TEXT NOT NULL REFERENCES users(id),
    updated_at  TEXT NOT NULL,
    UNIQUE (employee_id, period)
);
"""

INDEXES = """
CREATE INDEX IF NOT EXISTS ix_users_tenant_name ON users (tenant_id, name);
CREATE INDEX IF NOT EXISTS ix_users_manager ON users (manager_id);
CREATE INDEX IF NOT EXISTS ix_evaluations_employee ON evaluations (employee_id);
-- Name search is a case-insensitive prefix LIKE. SQLite can only use an index for that when the
-- index uses NOCASE collation; with the BINARY index above it scanned every row of the tenant
-- (see docs/perf_search_slowdown.md).
CREATE INDEX IF NOT EXISTS ix_users_tenant_name_nocase ON users (tenant_id, name COLLATE NOCASE);
"""

USER_COLUMNS = "id, tenant_id, name, department, role, manager_id"
EVAL_COLUMNS = "id, tenant_id, employee_id, period, score, comment, updated_by, updated_at"


def like_prefix(text: str) -> str:
    """A LIKE pattern matching names that start with ``text``: % and _ typed by a user are literal."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escaped + "%"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Repo:
    """One connection guarded by a lock (FastAPI runs sync endpoints in a thread pool).

    Several processes may share one database file (e.g. several app workers), so writes wait
    for the file lock instead of failing at once.
    """

    def __init__(self, path: str = ":memory:"):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, timeout=30, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA busy_timeout = 30000")
        if path != ":memory:":
            self._enable_wal()
        self._db.executescript(SCHEMA)
        self._db.executescript(INDEXES)

    def _enable_wal(self, attempts: int = 100, wait: float = 0.05) -> None:
        """Switch the file to WAL mode, retrying while another process holds it.

        Changing journal_mode needs an exclusive lock, and SQLite may report "database is
        locked" at once instead of honouring busy_timeout when several processes open the
        same new file together. (The tests give each pytest-xdist worker its own file, and pass
        without this retry; it stays for deployments where processes do share one file.)
        """
        for attempt in range(attempts):
            try:
                self._db.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) or attempt == attempts - 1:
                    raise
                time.sleep(wait)

    # --- helpers -----------------------------------------------------------------
    def _one(self, sql: str, args: tuple = ()) -> dict | None:
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def _write(self, sql: str, args: tuple) -> None:
        with self._lock:
            self._db.execute(sql, args)

    # --- tenants and users -------------------------------------------------------
    def create_tenant(self, name: str) -> str:
        tenant_id = f"t_{uuid.uuid4().hex}"
        self._write("INSERT INTO tenants (id, name) VALUES (?, ?)", (tenant_id, name))
        return tenant_id

    def create_user(
        self, tenant_id: str, name: str, role: str, manager_id: str | None = None, department: str = ""
    ) -> tuple[dict, str]:
        """Returns (user, token). Only the token's hash is stored."""
        if role not in ROLES:
            raise ValueError(f"unknown role: {role}")
        user_id = f"u_{uuid.uuid4().hex}"
        token = secrets.token_urlsafe(24)
        self._write(
            "INSERT INTO users (id, tenant_id, name, department, role, manager_id, token_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, tenant_id, name, department, role, manager_id, hash_token(token)),
        )
        return self.get_user(user_id), token

    def user_by_token(self, token: str) -> dict | None:
        return self._one(f"SELECT {USER_COLUMNS} FROM users WHERE token_hash = ?", (hash_token(token),))

    def get_user(self, user_id: str) -> dict | None:
        return self._one(f"SELECT {USER_COLUMNS} FROM users WHERE id = ?", (user_id,))

    def list_users(
        self,
        tenant_id: str,
        q: str | None = None,
        scope: tuple[str, str | None] = ("tenant", None),
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict]:
        """Employees of one tenant, ordered by (name, id) so pages never overlap or skip.

        scope comes from authz.list_scope: ("tenant", None) | ("self_and_reports", id) | ("self", id).
        limit=None returns every matching row (kept for callers that need all of them).
        """
        where, args = ["tenant_id = ?"], [tenant_id]
        kind, who = scope
        if kind == "self_and_reports":
            where.append("(id = ? OR manager_id = ?)")
            args += [who, who]
        elif kind == "self":
            where.append("id = ?")
            args.append(who)
        elif kind != "tenant":
            raise ValueError(f"unknown list scope {kind}")
        if q:
            where.append("name LIKE ? ESCAPE '\\'")
            args.append(like_prefix(q))
        sql = f"SELECT {USER_COLUMNS} FROM users WHERE {' AND '.join(where)} ORDER BY name, id"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            args += [limit, offset]
        return self._all(sql, tuple(args))

    # --- evaluations -------------------------------------------------------------
    def get_evaluation(self, evaluation_id: str) -> dict | None:
        return self._one(f"SELECT {EVAL_COLUMNS} FROM evaluations WHERE id = ?", (evaluation_id,))

    def evaluations_for(self, employee_id: str) -> list[dict]:
        return self._all(
            f"SELECT {EVAL_COLUMNS} FROM evaluations WHERE employee_id = ? ORDER BY period", (employee_id,)
        )

    def create_evaluation(
        self, tenant_id: str, employee_id: str, period: str, score: int, comment: str, updated_by: str
    ) -> dict:
        evaluation_id = f"e_{uuid.uuid4().hex}"
        self._write(
            f"INSERT INTO evaluations ({EVAL_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (evaluation_id, tenant_id, employee_id, period, score, comment, updated_by, _now()),
        )
        return self.get_evaluation(evaluation_id)

    def update_evaluation(self, evaluation_id: str, score: int, comment: str, updated_by: str) -> dict:
        self._write(
            "UPDATE evaluations SET score = ?, comment = ?, updated_by = ?, updated_at = ? WHERE id = ?",
            (score, comment, updated_by, _now(), evaluation_id),
        )
        return self.get_evaluation(evaluation_id)
