"""Every /api/* response must tell browsers and proxies not to keep a copy.

ZAP baseline (run 49119534113) reported "Storable and Cacheable Content" (10049): no Cache-Control
header, so HR and evaluation data could stay in a shared PC's browser cache or a proxy.
"""
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from hr_app.main import create_app
from hr_app.repo import Repo


@pytest.fixture
def setup():
    app = create_app(Repo(":memory:"))
    repo = app.state.repo
    tenant = repo.create_tenant("架空の会社")
    hr, hr_token = repo.create_user(tenant, "人事 架空", "hr")
    staff, staff_token = repo.create_user(tenant, "社員 架空", "employee")
    evaluation = repo.create_evaluation(tenant, staff["id"], "2026H2", 3, "架空の評価", hr["id"])
    return TestClient(app), {"hr": hr_token, "staff": staff_token}, staff, evaluation


def assert_no_store(response):
    assert response.headers.get("cache-control") == "no-store", response.request.url
    assert response.headers.get("pragma") == "no-cache", response.request.url


def test_successful_responses_with_hr_data_are_not_stored(setup):
    client, tokens, staff, evaluation = setup
    auth = {"Authorization": f"Bearer {tokens['hr']}"}
    responses = [
        client.get("/api/employees", headers=auth),
        client.get("/api/employees?q=社員", headers=auth),
        client.get(f"/api/employees/{staff['id']}", headers=auth),
        client.get(f"/api/employees/{staff['id']}/evaluations", headers=auth),
        client.get(f"/api/evaluations?employee_id={staff['id']}", headers=auth),
        client.put(f"/api/evaluations/{evaluation['id']}", headers=auth, json={"score": 4}),
        client.post(
            "/api/evaluations",
            headers=auth,
            json={"employee_id": staff["id"], "period": "2026H1", "score": 2, "comment": "架空"},
        ),
    ]
    assert [r.status_code for r in responses] == [200, 200, 200, 200, 200, 200, 201]
    for r in responses:
        assert_no_store(r)


def test_error_responses_are_not_stored_either(setup):
    client, tokens, staff, evaluation = setup
    staff_auth = {"Authorization": f"Bearer {tokens['staff']}"}
    hr_auth = {"Authorization": f"Bearer {tokens['hr']}"}
    responses = {
        401: client.get("/api/employees"),
        403: client.put(f"/api/evaluations/{evaluation['id']}", headers=staff_auth, json={"score": 5}),
        404: client.get("/api/employees/u_does_not_exist", headers=hr_auth),
        422: client.put(f"/api/evaluations/{evaluation['id']}", headers=hr_auth, json={"score": 9}),
    }
    for status, r in responses.items():
        assert r.status_code == status
        assert_no_store(r)


def test_every_api_route_is_covered(setup):
    """A route added later must not slip past the header: call each /api route the app declares."""
    client, tokens, staff, evaluation = setup
    auth = {"Authorization": f"Bearer {tokens['hr']}"}
    routes = [r for r in client.app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")]
    assert len(routes) >= 6
    for route in routes:
        path = route.path.replace("{employee_id}", staff["id"]).replace("{evaluation_id}", evaluation["id"])
        for method in route.methods:
            assert_no_store(client.request(method, path, headers=auth, json={}))
