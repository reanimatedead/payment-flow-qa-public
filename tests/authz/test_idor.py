"""IDOR (insecure direct object reference) in the three places an ID can be swapped:
the URL path, the query string, and the JSON body (tenant_id / employee_id).
Each attack is paired with its legitimate twin, so a 403/404 cannot come from a broken endpoint.

Every response -- refused AND allowed -- is also searched for other people's / other companies'
names, evaluation comments and IDs (assert_no_leak), so a correct status code with a leaking
body still fails.
"""
from .cases import assert_no_leak
from .world import PERIOD


def _eval(world, key):
    return world.evaluations[key]


# --- 1. path ------------------------------------------------------------------------
def test_path_other_tenant_employee_id(client, world):
    h = world.headers("A.hr")
    own = client.get(f"/api/employees/{world.users['A.rep']['id']}", headers=h)
    assert own.status_code == 200
    assert_no_leak(own.json(), world, {world.name("A.rep")}, "path-tenant-twin")
    res = client.get(f"/api/employees/{world.users['B.rep']['id']}", headers=h)
    assert res.status_code == 404
    assert_no_leak(res.json(), world, set(), "path-tenant")


def test_path_colleague_evaluation(client, world):
    h = world.headers("A.rep")
    own = client.get(f"/api/employees/{world.users['A.rep']['id']}/evaluations", headers=h)
    assert own.status_code == 200
    assert_no_leak(own.json(), world, {world.comment("A.rep")}, "path-colleague-twin")
    res = client.get(f"/api/employees/{world.users['A.rep2']['id']}/evaluations", headers=h)
    assert res.status_code == 403
    assert_no_leak(res.json(), world, set(), "path-colleague")


def test_path_put_other_tenant_evaluation(client, repo, world):
    target = _eval(world, "B.rep")
    res = client.put(
        f"/api/evaluations/{target['id']}", json={"score": 1, "comment": "x"}, headers=world.headers("A.hr")
    )
    assert res.status_code == 404
    assert_no_leak(res.json(), world, set(), "path-put-tenant")
    assert repo.get_evaluation(target["id"])["comment"] == target["comment"]


# --- 2. query -----------------------------------------------------------------------
def test_query_employee_id_of_colleague(client, world):
    h = world.headers("A.rep")
    own = client.get("/api/evaluations", params={"employee_id": world.users["A.rep"]["id"]}, headers=h)
    assert own.status_code == 200
    assert_no_leak(own.json(), world, {world.comment("A.rep")}, "query-colleague-twin")
    res = client.get("/api/evaluations", params={"employee_id": world.users["A.rep2"]["id"]}, headers=h)
    assert res.status_code == 403
    assert_no_leak(res.json(), world, set(), "query-colleague")


def test_query_employee_id_of_other_tenant(client, world):
    h = world.headers("A.hr")
    own = client.get("/api/evaluations", params={"employee_id": world.users["A.rep"]["id"]}, headers=h)
    assert own.status_code == 200
    assert_no_leak(own.json(), world, {world.comment("A.rep")}, "query-tenant-eval-twin")
    res = client.get("/api/evaluations", params={"employee_id": world.users["B.rep"]["id"]}, headers=h)
    assert res.status_code == 404
    assert_no_leak(res.json(), world, set(), "query-tenant-eval")


def test_query_tenant_id_cannot_switch_company(client, world):
    h = world.headers("A.admin")
    own = client.get("/api/employees", params={"tenant_id": world.tenants["A"]}, headers=h)
    assert own.status_code == 200 and len(own.json()["employees"]) == len(world.keys("A"))
    assert_no_leak(own.json(), world, {world.name(k) for k in world.keys("A")}, "query-tenant-list-twin")
    res = client.get("/api/employees", params={"tenant_id": world.tenants["B"]}, headers=h)
    assert res.status_code == 404
    assert_no_leak(res.json(), world, set(), "query-tenant-list")


def test_query_search_does_not_cross_tenant(client, world):
    """Searching for another company's employee by name finds nothing."""
    b_name = world.name("B.rep")
    res = client.get("/api/employees", params={"q": b_name}, headers=world.headers("A.hr"))
    assert res.status_code == 200 and res.json()["employees"] == []
    assert_no_leak(res.json(), world, set(), "query-search")


# --- 3. JSON body -------------------------------------------------------------------
def test_body_tenant_id_on_update(client, repo, world):
    target = _eval(world, "A.rep")
    h = world.headers("A.mgr")
    res = client.put(
        f"/api/evaluations/{target['id']}",
        json={"score": 1, "comment": "moved", "tenant_id": world.tenants["B"]},
        headers=h,
    )
    assert res.status_code == 403
    assert_no_leak(res.json(), world, set(), "body-tenant-update")
    stored = repo.get_evaluation(target["id"])
    assert (stored["tenant_id"], stored["comment"]) == (world.tenants["A"], target["comment"])
    ok = client.put(f"/api/evaluations/{target['id']}", json={"score": 4, "comment": "ok"}, headers=h)
    assert ok.status_code == 200
    assert_no_leak(ok.json(), world, set(), "body-tenant-update-twin")


def test_body_employee_id_on_update_cannot_move_evaluation(client, repo, world):
    target = _eval(world, "A.rep")
    res = client.put(
        f"/api/evaluations/{target['id']}",
        json={"comment": "moved", "employee_id": world.users["A.outsider"]["id"]},
        headers=world.headers("A.mgr"),
    )
    assert res.status_code == 403
    assert_no_leak(res.json(), world, set(), "body-employee-update")
    stored = repo.get_evaluation(target["id"])
    assert (stored["employee_id"], stored["comment"]) == (world.users["A.rep"]["id"], target["comment"])


def test_body_employee_id_of_other_tenant_on_create(client, repo, world):
    b_rep = world.users["B.rep"]["id"]
    res = client.post(
        "/api/evaluations",
        json={"employee_id": b_rep, "period": "2027H1", "score": 5, "comment": "x"},
        headers=world.headers("A.hr"),
    )
    assert res.status_code == 404
    assert_no_leak(res.json(), world, set(), "body-employee-create")
    assert [e["period"] for e in repo.evaluations_for(b_rep)] == [PERIOD]


def test_body_tenant_id_on_create(client, repo, world):
    a_rep = world.users["A.rep"]["id"]
    h = world.headers("A.mgr")
    body = {"employee_id": a_rep, "period": "2027H1", "score": 4, "comment": "x"}
    res = client.post("/api/evaluations", json={**body, "tenant_id": world.tenants["B"]}, headers=h)
    assert res.status_code == 403
    assert_no_leak(res.json(), world, set(), "body-tenant-create")
    assert [e["period"] for e in repo.evaluations_for(a_rep)] == [PERIOD]
    ok = client.post("/api/evaluations", json=body, headers=h)
    assert ok.status_code == 201 and ok.json()["tenant_id"] == world.tenants["A"]
    assert_no_leak(ok.json(), world, set(), "body-tenant-create-twin")


def test_body_unknown_ownership_field_is_rejected(client, repo, world):
    """Mass assignment: fields the API does not define (e.g. updated_by) are refused, not ignored."""
    target = _eval(world, "A.rep")
    res = client.put(
        f"/api/evaluations/{target['id']}",
        json={"comment": "x", "updated_by": world.users["A.hr"]["id"]},
        headers=world.headers("A.mgr"),
    )
    assert res.status_code == 422
    assert_no_leak(res.json(), world, set(), "body-unknown-field")
    assert repo.get_evaluation(target["id"])["comment"] == target["comment"]
