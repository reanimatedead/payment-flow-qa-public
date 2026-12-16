"""Do the authorization tests actually catch a missing check?

Each mutant replaces one rule in hr_app.authz with monkeypatch (only for that test), runs the
same decision-table check that the normal suite runs, and expects the targeted rows to FAIL.
If a check still passed with the rule broken, the suite would be giving false confidence.

  1. Manager can read evaluations of people who are not their direct reports   -> M-05
  2. Tenant boundary removed (another company's records are reachable)          -> X-01, X-02, X-03
  3. Employee passes the hr-only checks: sees everyone in the list, opens
     colleagues' records and evaluations                                         -> E-01, E-02, E-04
  4. Permission check on evaluation update is missing: anyone in the company
     can update anyone's evaluation (incl. their own)                            -> A-04, H-04, M-07, E-05
  5. Permission check on evaluation CREATE is missing: anyone in the company
     can create anyone's evaluation (incl. their own)                            -> C-01, C-03, C-05, C-06, C-07
  6. get_employee checks the role BEFORE the tenant, so a manager/employee
     gets 403 (= "this ID exists") for another company's employee              -> X-05, X-06
     (rows X-01..X-03 stay green here: hr passes the role check and still hits
     the tenant check — which is exactly why X-05/X-06 had to be added)
  7. Create lets admin/employee create their OWN evaluation                    -> C-07
  8. update_evaluation checks the role BEFORE the tenant (403 for another
     company's evaluation)                                                      -> X-07
  Mutants 7 and 8 were added after an independent review (Gemini) showed that both
  breakages passed every test.

Two tests per mutant:
  * test_suite_detects_broken_rule: the targeted rows pass with the real rule and fail with the mutant.
  * test_only_targeted_rows_turn_red: ALL rows of the table are run under the mutant (each in a fresh pair of
    companies); exactly the targeted rows fail, so a red row points straight at the cause.

Save the evidence with:
  pytest tests/authz/test_mutation_check.py -v -rA | tee docs/authz_mutation_check_result.txt
"""
import pytest

from hr_app import authz
from hr_app.authz import Forbidden, NotFound
from hr_app.service import HRService, public_user

from .cases import check_case, load_cases
from .world import build_world

CASES = {c["case_id"]: c for c in load_cases()}

_real_can_view_employee = authz.can_view_employee
_real_can_view_evaluations = authz.can_view_evaluations


def _no_reporting_line_check(actor, employee):
    # Mutant 1: a manager may read anyone's evaluation in the tenant (reporting line not checked).
    if actor["role"] == "manager":
        return True
    return _real_can_view_evaluations(actor, employee)


def _no_tenant_check(actor, resource_tenant_id):
    # Mutant 2: tenant boundary removed.
    return None


def _employee_view_employee_as_hr(actor, employee):
    # Mutant 3a: employee treated like hr for the people list / detail.
    if actor["role"] == "employee":
        return True
    return _real_can_view_employee(actor, employee)


_real_list_scope = authz.list_scope


def _employee_list_scope_as_hr(actor):
    # Mutant 3c: employee gets hr's list scope (the list query applies authz.list_scope).
    if actor["role"] == "employee":
        return ("tenant", None)
    return _real_list_scope(actor)


def _employee_view_evaluations_as_hr(actor, employee):
    # Mutant 3b: employee treated like hr for reading evaluations.
    if actor["role"] == "employee":
        return True
    return _real_can_view_evaluations(actor, employee)


def _no_update_check(actor, employee):
    # Mutant 4: the permission check on evaluation update is missing.
    return True


def _no_create_check(actor, employee):
    # Mutant 5: the permission check on evaluation create is missing.
    return True


def _get_employee_role_before_tenant(self, actor, employee_id):
    # Mutant 6: checks in the wrong order (exists -> allowed? -> same tenant?).
    employee = self.repo.get_user(employee_id)
    if employee is None:
        raise NotFound()
    if not authz.can_view_employee(actor, employee):
        raise Forbidden()
    authz.ensure_same_tenant(actor, employee["tenant_id"])
    return public_user(employee)


_real_can_create_evaluation = authz.can_create_evaluation


def _self_create_for_weak_roles(actor, employee):
    # Mutant 7: admin/employee may create their own evaluation.
    if actor["id"] == employee["id"] and actor["role"] in ("admin", "employee"):
        return True
    return _real_can_create_evaluation(actor, employee)


def _update_role_before_tenant(self, actor, evaluation_id, score=None, comment=None, tenant_id=None, employee_id=None):
    # Mutant 8: update checks the permission before the tenant, so another company's evaluation answers 403.
    evaluation = self.repo.get_evaluation(evaluation_id)
    if evaluation is None:
        raise NotFound()
    if not authz.can_update_evaluation(actor, self.repo.get_user(evaluation["employee_id"])):
        raise Forbidden()
    authz.ensure_same_tenant(actor, evaluation["tenant_id"])
    return self.repo.update_evaluation(evaluation_id, score, comment, actor["id"])


MUTANTS = [
    pytest.param({"can_view_evaluations": _no_reporting_line_check}, ["M-05"], id="1-manager-reads-non-report"),
    pytest.param({"ensure_same_tenant": _no_tenant_check}, ["X-01", "X-02", "X-03", "X-04", "X-05", "X-06", "X-07"], id="2-no-tenant-boundary"),
    pytest.param(
        {
            "can_view_employee": _employee_view_employee_as_hr,
            "list_scope": _employee_list_scope_as_hr,
            "can_view_evaluations": _employee_view_evaluations_as_hr,
        },
        ["E-01", "E-02", "E-04"],
        id="3-employee-passes-hr-only-views",
    ),
    pytest.param(
        {"can_update_evaluation": _no_update_check}, ["A-04", "H-04", "M-07", "E-05"], id="4-no-update-permission-check"
    ),
    pytest.param(
        {"can_create_evaluation": _no_create_check}, ["C-01", "C-03", "C-05", "C-06", "C-07"], id="5-no-create-permission-check"
    ),
    pytest.param(
        {"HRService.get_employee": _get_employee_role_before_tenant}, ["X-05", "X-06"], id="6-role-checked-before-tenant"
    ),
    pytest.param({"can_create_evaluation": _self_create_for_weak_roles}, ["C-07"], id="7-weak-role-creates-own"),
    pytest.param(
        {"HRService.update_evaluation": _update_role_before_tenant}, ["X-07"], id="8-update-role-before-tenant"
    ),
]


def _apply(monkeypatch, rules: dict) -> None:
    for name, fn in rules.items():
        if name.startswith("HRService."):
            method = name.split(".", 1)[1]
            assert hasattr(HRService, method), f"unknown service method {method}"
            monkeypatch.setattr(HRService, method, fn)
            continue
        assert hasattr(authz, name), f"unknown rule {name}"
        monkeypatch.setattr(authz, name, fn)


@pytest.mark.parametrize("rules, case_ids", MUTANTS)
def test_suite_detects_broken_rule(monkeypatch, client, repo, rules, case_ids):
    # Control: with the real rules, the targeted cases pass.
    for cid in case_ids:
        check_case(client, repo, build_world(repo), CASES[cid])

    _apply(monkeypatch, rules)
    for cid in case_ids:
        with pytest.raises(AssertionError) as caught:
            check_case(client, repo, build_world(repo), CASES[cid])
        print(f"[mutant {'+'.join(rules)}] {cid} failed as expected: {caught.value}")


@pytest.mark.parametrize("rules, case_ids", MUTANTS)
def test_only_targeted_rows_turn_red(monkeypatch, client, repo, rules, case_ids):
    """The mutant is narrow: only the targeted rows turn red, so the failure points at the cause."""
    _apply(monkeypatch, rules)
    red = []
    for cid, case in CASES.items():
        try:
            check_case(client, repo, build_world(repo), case)
        except AssertionError:
            red.append(cid)
    print(f"[mutant {'+'.join(rules)}] red rows: {red}")
    assert red == case_ids
