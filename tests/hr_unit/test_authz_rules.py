"""Unit tests for hr_app.authz: each rule on its own, without HTTP or a database."""
import pytest

from hr_app import authz

T = "t_a"


def user(uid, role, manager=None, tenant=T):
    return {"id": uid, "role": role, "manager_id": manager, "tenant_id": tenant}


ADMIN, HR = user("admin", "admin"), user("hr", "hr")
MGR, REP, OTHER = user("mgr", "manager"), user("rep", "employee", "mgr"), user("other", "employee", "x")


def test_other_tenant_is_not_found_not_forbidden():
    with pytest.raises(authz.NotFound):
        authz.ensure_same_tenant(HR, "t_b")
    authz.ensure_same_tenant(HR, T)  # same tenant: no exception


@pytest.mark.parametrize("actor, target, expected", [
    (ADMIN, REP, True), (HR, REP, True), (MGR, REP, True), (MGR, OTHER, False),
    (REP, REP, True), (REP, OTHER, False),
])
def test_can_view_employee(actor, target, expected):
    assert authz.can_view_employee(actor, target) is expected


@pytest.mark.parametrize("actor, target, expected", [
    (ADMIN, REP, False), (HR, OTHER, True), (MGR, REP, True), (MGR, OTHER, False), (MGR, MGR, True),
    (REP, REP, True), (REP, OTHER, False),
])
def test_can_view_evaluations(actor, target, expected):
    assert authz.can_view_evaluations(actor, target) is expected


@pytest.mark.parametrize("actor, target, expected", [
    (ADMIN, REP, False), (HR, OTHER, True), (HR, HR, False), (MGR, REP, True), (MGR, OTHER, False),
    (MGR, MGR, False), (REP, REP, False), (REP, OTHER, False),
])
def test_can_update_evaluation(actor, target, expected):
    assert authz.can_update_evaluation(actor, target) is expected
