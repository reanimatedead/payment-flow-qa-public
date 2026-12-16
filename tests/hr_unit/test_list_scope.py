"""The employee list applies its visibility rule inside SQL (authz.list_scope), while the detail
endpoint uses authz.can_view_employee. Two rules for one idea can drift apart, so this checks they
agree for every actor/target pair in two fictitious companies, and that paging never leaks,
duplicates or skips anyone.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from hr_app import authz
from hr_app.main import create_app
from hr_app.repo import Repo
from tests.authz.world import build_world


@pytest.fixture
def repo(tmp_path):
    return Repo(str(tmp_path / "scope.sqlite"))


@pytest.fixture
def client(repo):
    return TestClient(create_app(repo))


def test_list_scope_agrees_with_can_view_employee(repo):
    world = build_world(repo)
    for actor_key, actor in world.users.items():
        listed = {u["id"] for u in repo.list_users(actor["tenant_id"], None, authz.list_scope(actor))}
        allowed = {
            u["id"]
            for u in world.users.values()
            if u["tenant_id"] == actor["tenant_id"] and authz.can_view_employee(actor, u)
        }
        assert listed == allowed, actor_key


def _make_people(repo, n):
    tenant = repo.create_tenant("架空株式会社P")
    _, hr_token = repo.create_user(tenant, "人事", "hr", None, "人事")
    mgr, mgr_token = repo.create_user(tenant, "上長", "manager", None, "営業")
    for i in range(n):
        repo.create_user(tenant, f"社員{i:04d}", "employee", mgr["id"] if i < 3 else None, "営業")
    other = repo.create_tenant("架空株式会社Q")
    for i in range(5):
        repo.create_user(other, f"社員{i:04d}", "employee", None, "営業")
    return tenant, hr_token, mgr_token


def test_pages_cover_everyone_once_in_order(repo, client):
    tenant, hr_token, _ = _make_people(repo, 120)
    h = {"Authorization": f"Bearer {hr_token}"}
    seen, offset, pages = [], 0, 0
    while offset is not None:
        res = client.get("/api/employees", params={"limit": 50, "offset": offset}, headers=h)
        assert res.status_code == 200
        body = res.json()
        assert len(body["employees"]) <= 50
        seen += body["employees"]
        offset, pages = body["next_offset"], pages + 1
    assert pages == 3  # 122 people -> 50 + 50 + 22
    ids = [e["id"] for e in seen]
    assert len(ids) == len(set(ids)) == 122
    assert all(e["tenant_id"] == tenant for e in seen)
    assert [(e["name"], e["id"]) for e in seen] == sorted((e["name"], e["id"]) for e in seen)


def test_default_page_is_50_and_last_page_has_no_next(repo, client):
    _, hr_token, _ = _make_people(repo, 60)
    h = {"Authorization": f"Bearer {hr_token}"}
    first = client.get("/api/employees", headers=h).json()
    assert len(first["employees"]) == 50 and first["next_offset"] == 50
    last = client.get("/api/employees", params={"offset": 50}, headers=h).json()
    assert len(last["employees"]) == 12 and last["next_offset"] is None


def test_manager_page_counts_only_own_team(repo, client):
    _, _, mgr_token = _make_people(repo, 120)
    body = client.get("/api/employees", params={"limit": 2}, headers={"Authorization": f"Bearer {mgr_token}"}).json()
    # self + 3 reports = 4 visible people: a page of 2 must be full and point to the next page.
    assert len(body["employees"]) == 2 and body["next_offset"] == 2


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 201}, {"offset": -1}, {"offset": 10_001}, {"limit": "x"}]
)
def test_out_of_range_paging_is_rejected(repo, client, params):
    _, hr_token, _ = _make_people(repo, 1)
    res = client.get("/api/employees", params=params, headers={"Authorization": f"Bearer {hr_token}"})
    assert res.status_code == 422


def test_demoted_manager_no_longer_sees_old_reports(repo, client):
    """Someone stepped down from manager to employee, but two people still have them as manager_id
    (the reporting line was not updated yet). The role decides: they see only themselves."""
    tenant = repo.create_tenant("架空株式会社R")
    former, token = repo.create_user(tenant, "元上長", "employee", None, "営業")
    for i in range(2):
        repo.create_user(tenant, f"元部下{i}", "employee", former["id"], "営業")
    body = client.get("/api/employees", headers={"Authorization": f"Bearer {token}"}).json()
    assert [e["id"] for e in body["employees"]] == [former["id"]]
    assert authz.list_scope(former) == ("self", former["id"])


def test_manager_condition_stays_inside_the_tenant_and_the_search(repo, client):
    """The manager's condition is "(self OR my reports)" ANDed with tenant and search. Without the
    brackets it becomes "tenant AND self OR my reports AND search", which (found by review, 2026-12-16)
    no other test noticed. Two rows make that visible: a person in ANOTHER company whose manager_id
    wrongly points at this manager, and the manager's own row when the search does not match it."""
    tenant = repo.create_tenant("架空株式会社S")
    mgr, token = repo.create_user(tenant, "上長S", "manager", None, "営業")
    report, _ = repo.create_user(tenant, "部下S", "employee", mgr["id"], "営業")
    other = repo.create_tenant("架空株式会社T")
    stray, _ = repo.create_user(other, "他社の人", "employee", mgr["id"], "営業")  # broken data on purpose
    h = {"Authorization": f"Bearer {token}"}
    listed = {e["id"] for e in client.get("/api/employees", headers=h).json()["employees"]}
    assert listed == {mgr["id"], report["id"]}
    searched = {e["id"] for e in client.get("/api/employees", params={"q": "部下"}, headers=h).json()["employees"]}
    assert searched == {report["id"]}
    assert stray["id"] not in listed | searched


def test_last_reachable_page_says_narrow_instead_of_a_refused_offset(repo, client, tmp_path):
    """The API refuses offset > MAX_OFFSET (10,000). Found by review: the page at offset 10,000 used
    to return next_offset 10,050, which the next request was refused for. Now it stops and says so."""
    import sqlite3
    import uuid

    from hr_app.repo import hash_token

    tenant = repo.create_tenant("架空株式会社U")
    _, token = repo.create_user(tenant, "人事U", "hr", None, "人事")
    db = sqlite3.connect(tmp_path / "scope.sqlite")  # the same file the repo fixture opened
    with db:
        db.executemany(
            "INSERT INTO users (id, tenant_id, name, department, role, manager_id, token_hash)"
            " VALUES (?, ?, ?, ?, 'employee', NULL, ?)",
            [(f"u_{uuid.uuid4().hex}", tenant, f"社員{i:05d}", "x", hash_token(uuid.uuid4().hex)) for i in range(10_100)],
        )
    db.close()
    h = {"Authorization": f"Bearer {token}"}
    near_end = client.get("/api/employees", params={"offset": 9_950}, headers=h).json()
    assert near_end["next_offset"] == 10_000 and near_end["narrow_with_search"] is False
    end = client.get("/api/employees", params={"offset": 10_000}, headers=h).json()
    assert len(end["employees"]) == 50
    assert end["next_offset"] is None and end["narrow_with_search"] is True
    # The search still reaches people beyond the cap.
    beyond = client.get("/api/employees", params={"q": "社員1009"}, headers=h).json()
    assert [e["name"] for e in beyond["employees"]] == [f"社員1009{i}" for i in range(10)]
