"""Authorization rules — the specification the tests check.

Rules (see docs/authz_decision_table.md):
- Another tenant's data never exists for the caller: 404, never 403 (a 403 would confirm the ID is real).
- admin: manages people records (employee list / detail) but cannot read or write evaluations.
- hr: reads and writes every evaluation in the tenant, except their own.
- manager: sees self + direct reports; reads/writes direct reports' evaluations; reads own evaluation.
- employee: sees only self; reads own evaluation; writes nothing.
- Nobody edits their own evaluation.

``service.py`` calls these through the module (``authz.can_view_evaluations(...)``) so that the
mutation check can swap one rule out with monkeypatch and prove the tests notice.
"""
from __future__ import annotations


class NotFound(Exception):
    """Missing, or belongs to another tenant (deliberately indistinguishable)."""


class Forbidden(Exception):
    """Exists in the caller's tenant, but the caller's role/relationship does not allow it."""


def ensure_same_tenant(actor: dict, resource_tenant_id: str) -> None:
    if actor["tenant_id"] != resource_tenant_id:
        raise NotFound()


def is_direct_report(actor: dict, employee: dict) -> bool:
    return actor["role"] == "manager" and employee["manager_id"] == actor["id"]


def can_view_employee(actor: dict, employee: dict) -> bool:
    if actor["role"] in ("admin", "hr"):
        return True
    return actor["id"] == employee["id"] or is_direct_report(actor, employee)


def list_scope(actor: dict) -> tuple[str, str | None]:
    """Who appears in the employee LIST for this actor, as a rule the database can apply.

    Same rule as can_view_employee, but expressed so the query reads only the rows the caller may
    see (a manager of 9 people no longer loads all 200,000 employees and filters them in Python).
    tests/hr_unit/test_list_scope.py checks that the two agree for every actor/target pair.
    """
    if actor["role"] in ("admin", "hr"):
        return ("tenant", None)
    if actor["role"] == "manager":
        return ("self_and_reports", actor["id"])
    return ("self", actor["id"])


def can_view_evaluations(actor: dict, employee: dict) -> bool:
    if actor["role"] == "admin":
        return False
    if actor["role"] == "hr" or actor["id"] == employee["id"]:
        return True
    return is_direct_report(actor, employee)


def can_edit_evaluation(actor: dict, employee: dict) -> bool:
    if actor["id"] == employee["id"]:
        return False
    if actor["role"] == "hr":
        return True
    return is_direct_report(actor, employee)


def can_create_evaluation(actor: dict, employee: dict) -> bool:
    """The check on POST /api/evaluations. Same rule as editing: hr for anyone but themselves,
    a manager for direct reports only, nobody for their own evaluation, admin/employee never.
    Kept as its own function so the mutation check can remove it without touching update."""
    return can_edit_evaluation(actor, employee)


def can_update_evaluation(actor: dict, employee: dict) -> bool:
    """The check on PUT /api/evaluations/{id}: you must be allowed to see it AND to edit it."""
    return can_view_evaluations(actor, employee) and can_edit_evaluation(actor, employee)
