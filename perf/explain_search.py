"""Prints SQLite's query plan and timing for the employee-name search, using the app's own SQL.

Run:  python perf/explain_search.py perf/out/hr_perf.sqlite
"""
from __future__ import annotations

import sqlite3
import sys
import time

from hr_app.repo import USER_COLUMNS, like_prefix

SQL = f"SELECT {USER_COLUMNS} FROM users WHERE tenant_id = ? AND name LIKE ? ESCAPE '\\' ORDER BY name"


def main(path: str) -> None:
    db = sqlite3.connect(path)
    tenant = db.execute("SELECT tenant_id FROM users WHERE name = '人事担当-big'").fetchone()[0]
    size = db.execute("SELECT count(*) FROM users WHERE tenant_id = ?", (tenant,)).fetchone()[0]
    print(f"tenant rows: {size}")
    for q in ("社員0123", "社員01234", "%"):
        plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + SQL, (tenant, like_prefix(q)))]
        t = time.perf_counter()
        n = len(db.execute(SQL, (tenant, like_prefix(q))).fetchall())
        print(f"q={q!r}: {n} rows, {(time.perf_counter() - t) * 1000:.2f} ms, plan={plan}")


if __name__ == "__main__":
    main(sys.argv[1])
