"""Builds a large, fictitious SQLite database for the k6 load test.

Run:  python perf/seed.py perf/out/hr_perf.sqlite --big-tenant 200000 --tenants 50 --per-tenant 2000

* One large company (the "big tenant") plus many normal-sized companies, so a query that only
  narrows by tenant_id and then scans every row of that tenant shows up as slow.
* The schema (tables and indexes) comes from hr_app.repo.Repo itself: the load test always runs
  against exactly the schema the app creates. Rows are bulk-inserted in one transaction for speed.
* Reporting lines are real (since 2026-12-16): in every company, people come in groups of 10 —
  one manager and 9 direct reports. The UI's main users during the evaluation period are managers,
  so the load test must log in as managers, not only as hr (finding K2 of the 2026-12-14 review).
* Tokens for the load-test actors are written to perf/out/actors.json (git-ignored). They are
  random strings for fictitious users in a throwaway local database, but are still never committed.
"""
from __future__ import annotations

import argparse
import json
import secrets
import sqlite3
import uuid
from pathlib import Path

from hr_app.repo import Repo, hash_token

PERIOD = "2026H2"


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


GROUP = 10  # 1 manager + 9 direct reports


def build(path: Path, big: int, tenants: int, per_tenant: int, actor_managers: int, drop_index: list[str]) -> dict:
    if path.exists():
        raise SystemExit(f"{path} already exists; choose a new file name")
    path.parent.mkdir(parents=True, exist_ok=True)
    Repo(str(path))  # creates tables + indexes exactly as the app does

    db = sqlite3.connect(path)
    db.execute("PRAGMA foreign_keys = ON")
    actors: dict = {}
    with db:
        sizes = [("big", big)] + [(f"t{n:03d}", per_tenant) for n in range(tenants)]
        for label, size in sizes:
            tid = _uid("t")
            db.execute("INSERT INTO tenants (id, name) VALUES (?, ?)", (tid, f"架空株式会社-{label}"))
            hr_id, hr_token = _uid("u"), secrets.token_urlsafe(24)
            db.execute(
                "INSERT INTO users (id, tenant_id, name, department, role, manager_id, token_hash)"
                " VALUES (?, ?, ?, ?, 'hr', NULL, ?)",
                (hr_id, tid, f"人事担当-{label}", "人事", hash_token(hr_token)),
            )
            rows = []
            tokens: dict[str, str] = {}  # only for the managers the load test logs in as
            manager_id = None
            for i in range(size):
                # Names share a prefix ("社員" + 6 digits), so "社員0123" matches 100 people and
                # "社員01234" matches 10: a realistic "type the first few characters" search.
                uid = _uid("u")
                if i % GROUP == 0:
                    manager_id, role, boss = uid, "manager", None
                else:
                    role, boss = "employee", manager_id
                token = secrets.token_urlsafe(24)
                if label == "big" and role == "manager" and i // GROUP < actor_managers:
                    tokens[uid] = token
                rows.append((uid, tid, f"社員{i:06d}", f"部署{(i // GROUP) % 40:02d}", role, boss,
                             hash_token(token)))
            db.executemany(
                "INSERT INTO users (id, tenant_id, name, department, role, manager_id, token_hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            if label == "big":
                # Each load-test manager gets an evaluation row for each of their 9 reports.
                managers, ev = [], []
                for r in rows:
                    if r[0] in tokens:
                        managers.append({"token": tokens[r[0]], "reports": [], "evaluations": []})
                    elif r[5] in tokens:
                        eid = _uid("e")
                        ev.append((eid, tid, r[0], PERIOD, 3, "初期コメント", hr_id, "2026-12-01T00:00:00+00:00"))
                        managers[-1]["reports"].append(r[0])
                        managers[-1]["evaluations"].append(eid)
                db.executemany(
                    "INSERT INTO evaluations (id, tenant_id, employee_id, period, score, comment, updated_by,"
                    " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ev,
                )
                actors = {"hr_token": hr_token, "managers": managers, "big_tenant_size": size}
    for name in drop_index:  # reproduce an older schema, e.g. the one before the search fix
        db.execute(f'DROP INDEX IF EXISTS "{name}"')
    db.execute("ANALYZE")
    db.close()
    return actors


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("db", type=Path)
    p.add_argument("--big-tenant", type=int, default=200_000)
    p.add_argument("--tenants", type=int, default=50)
    p.add_argument("--per-tenant", type=int, default=2_000)
    p.add_argument("--actor-managers", type=int, default=2_000,
                   help="managers of the big company the load test logs in as (each has 9 reports)")
    p.add_argument("--actors", type=Path, default=Path("perf/out/actors.json"))
    p.add_argument("--drop-index", action="append", default=[],
                   help="drop this index after seeding (repeatable); see docs/perf_search_slowdown.md")
    a = p.parse_args()
    actors = build(a.db, a.big_tenant, a.tenants, a.per_tenant, a.actor_managers, a.drop_index)
    a.actors.parent.mkdir(parents=True, exist_ok=True)
    a.actors.write_text(json.dumps(actors), encoding="utf-8")
    total = a.big_tenant + a.tenants * a.per_tenant
    evals = sum(len(m["evaluations"]) for m in actors["managers"])
    print(f"seeded {a.db}: {a.tenants + 1} tenants, {total} employees ({total // GROUP} managers), "
          f"{len(actors['managers'])} load-test managers, {evals} evaluations; actors -> {a.actors}")


if __name__ == "__main__":
    main()
