"""Every row of docs/authz_decision_table.csv: status code + no other person's / company's data."""
import pytest

from .cases import load_cases, check_case

CASES = load_cases()


def test_table_size_is_within_design_budget():
    # 2 tenants x 4 roles x 5 operations x 3 relations = 120 raw combinations, compressed to 25-35.
    assert 25 <= len(CASES) <= 35
    assert len({c["case_id"] for c in CASES}) == len(CASES)


@pytest.mark.parametrize("case", CASES, ids=[c["case_id"] for c in CASES])
def test_decision_table(client, repo, world, case):
    check_case(client, repo, world, case)


def test_missing_or_unknown_token_is_401(client, world):
    assert client.get("/api/employees").status_code == 401
    assert client.get("/api/employees", headers={"Authorization": "Bearer not-a-real-token"}).status_code == 401
    rep_id = world.users["A.rep"]["id"]
    assert client.get(f"/api/employees/{rep_id}/evaluations").status_code == 401


def test_unknown_id_and_other_tenant_id_look_identical(client, world):
    """An attacker must not be able to tell 'exists in another company' from 'does not exist'."""
    h = world.headers("A.hr")
    other = client.get(f"/api/employees/{world.users['B.rep']['id']}", headers=h)
    missing = client.get("/api/employees/u_doesnotexist", headers=h)
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()
