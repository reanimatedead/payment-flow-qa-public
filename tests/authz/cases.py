"""Loads docs/authz_decision_table.csv and checks one row against the running app.

The CSV is the single source of truth: the document reviewers read is exactly what runs.
``check_case`` is shared with the mutation check, which expects it to raise AssertionError
once an authorization rule is removed.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from hr_app.repo import Repo

from .world import PEOPLE, World

CREATE_PERIOD = "2027H1"  # the world only holds 2026H2 evaluations, so a create never collides

TABLE = Path(__file__).resolve().parents[2] / "docs" / "authz_decision_table.csv"

VISIBLE = {
    "all": tuple(PEOPLE),
    "self+reports": ("mgr", "rep", "rep2"),
    "self": ("rep",),
}


def load_cases() -> list[dict]:
    with TABLE.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def assert_no_leak(body: object, world: World, allowed: set[str], case_id: str) -> None:
    """Fails if the response contains any name/comment/ID except the ones explicitly allowed."""
    text = json.dumps(body, ensure_ascii=False)
    leaked = [desc for marker, desc in world.all_markers().items() if marker not in allowed and marker in text]
    assert not leaked, f"{case_id}: response leaks {leaked}"


def check_case(client, repo: Repo, world: World, case: dict) -> None:
    cid, actor, op, target = case["case_id"], case["actor"], case["operation"], case["target"]
    expected = int(case["expected_status"])
    headers = world.headers(actor)

    if op == "list":
        res = client.get("/api/employees", headers=headers)
        assert res.status_code == expected, f"{cid}: status {res.status_code} != {expected}"
        tenant = actor.split(".")[0]
        want = {world.name(f"{tenant}.{k}") for k in VISIBLE[case["expected_visible"]]}
        got = {e["name"] for e in res.json()["employees"]}
        assert got == want, f"{cid}: visible {sorted(got)} != expected {sorted(want)}"
        assert all(e["tenant_id"] == world.tenants[tenant] for e in res.json()["employees"]), cid
        assert_no_leak(res.json(), world, want, cid)
        return

    if op == "detail":
        res = client.get(f"/api/employees/{world.users[target]['id']}", headers=headers)
        allowed = {world.name(target)} if expected == 200 else set()
    elif op == "eval_view":
        res = client.get(f"/api/employees/{world.users[target]['id']}/evaluations", headers=headers)
        allowed = {world.comment(target)} if expected == 200 else set()
    elif op == "eval_update":
        evaluation = world.evaluations[target]
        new_comment = f"更新:{cid}:{world.tag}"
        res = client.put(
            f"/api/evaluations/{evaluation['id']}", json={"score": 2, "comment": new_comment}, headers=headers
        )
        stored = repo.get_evaluation(evaluation["id"])
        if expected == 200:
            assert stored["comment"] == new_comment and stored["score"] == 2, f"{cid}: update not stored"
            assert stored["updated_by"] == world.users[actor]["id"], f"{cid}: updated_by not recorded"
            world.evaluations[target] = stored  # later checks in the same world compare against this
        else:
            assert stored["comment"] == evaluation["comment"], f"{cid}: refused update still changed the record"
            assert stored["score"] == evaluation["score"], f"{cid}: refused update still changed the score"
        allowed = {new_comment}
    elif op == "eval_create":
        employee = world.users[target]
        new_comment = f"新規:{cid}:{world.tag}"
        before = repo.evaluations_for(employee["id"])
        res = client.post(
            "/api/evaluations",
            json={"employee_id": employee["id"], "period": CREATE_PERIOD, "score": 4, "comment": new_comment},
            headers=headers,
        )
        after = repo.evaluations_for(employee["id"])
        if expected == 201:
            created = [e for e in after if e["period"] == CREATE_PERIOD]
            assert len(created) == 1, f"{cid}: evaluation not stored"
            assert created[0]["comment"] == new_comment, f"{cid}: stored comment differs"
            assert created[0]["tenant_id"] == employee["tenant_id"], f"{cid}: stored in the wrong tenant"
            assert created[0]["updated_by"] == world.users[actor]["id"], f"{cid}: author not recorded"
        else:
            assert after == before, f"{cid}: refused create still wrote a record"
        allowed = {new_comment}
    else:
        raise ValueError(f"unknown operation {op}")

    assert res.status_code == expected, f"{cid}: status {res.status_code} != {expected} ({res.text[:200]})"
    assert_no_leak(res.json(), world, allowed, cid)
    if op == "eval_view" and expected == 200:
        rows = res.json()["evaluations"]
        assert rows and all(r["employee_id"] == world.users[target]["id"] for r in rows), cid
