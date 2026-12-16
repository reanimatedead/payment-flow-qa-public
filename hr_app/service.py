"""Use cases. Order of checks is always: exists? -> same tenant? (404) -> allowed? (403).

The tenant always comes from the authenticated user, never from the request. A tenant_id or
employee_id sent in a query or body is only compared against the real value; it can never
widen what the caller reaches.
"""
from __future__ import annotations

from . import authz
from .authz import Forbidden, NotFound
from .repo import Repo

DEFAULT_PAGE = 50  # rows per page of the employee list; the API caps a request at MAX_PAGE
MAX_PAGE = 200
# OFFSET makes the database step over every earlier row, so a request deep into a 200,000-person
# list costs more the further it goes. Past this point, the caller narrows with the name search.
MAX_OFFSET = 10_000

PUBLIC_USER_FIELDS = ("id", "tenant_id", "name", "department", "role", "manager_id")


def public_user(user: dict) -> dict:
    return {k: user[k] for k in PUBLIC_USER_FIELDS}


class HRService:
    def __init__(self, repo: Repo):
        self.repo = repo

    # --- lookups that apply the tenant boundary ------------------------------------
    def _employee_in_tenant(self, actor: dict, employee_id: str) -> dict:
        employee = self.repo.get_user(employee_id)
        if employee is None:
            raise NotFound()
        authz.ensure_same_tenant(actor, employee["tenant_id"])
        return employee

    def _evaluation_in_tenant(self, actor: dict, evaluation_id: str) -> dict:
        evaluation = self.repo.get_evaluation(evaluation_id)
        if evaluation is None:
            raise NotFound()
        authz.ensure_same_tenant(actor, evaluation["tenant_id"])
        return evaluation

    # --- employees -----------------------------------------------------------------
    def list_employees(
        self,
        actor: dict,
        tenant_id: str | None = None,
        q: str | None = None,
        limit: int = DEFAULT_PAGE,
        offset: int = 0,
    ) -> dict:
        """One page of the employees the caller may see: {"employees": [...], "next_offset": int | None}.

        The visibility rule runs inside the query (authz.list_scope), so paging counts only rows the
        caller may see. One extra row is read to know whether another page exists.
        """
        if tenant_id is not None:
            authz.ensure_same_tenant(actor, tenant_id)
        rows = self.repo.list_users(actor["tenant_id"], q, authz.list_scope(actor), limit + 1, offset)
        has_more = len(rows) > limit
        next_offset = offset + limit if has_more else None
        # Never hand out an offset the API would refuse (it caps offset at MAX_OFFSET). Past that
        # point the list stops and says so, and the caller narrows with the name search instead.
        narrow_with_search = next_offset is not None and next_offset > MAX_OFFSET
        return {
            "employees": [public_user(u) for u in rows[:limit]],
            "next_offset": None if narrow_with_search else next_offset,
            "narrow_with_search": narrow_with_search,
        }

    def get_employee(self, actor: dict, employee_id: str) -> dict:
        employee = self._employee_in_tenant(actor, employee_id)
        if not authz.can_view_employee(actor, employee):
            raise Forbidden()
        return public_user(employee)

    # --- evaluations ---------------------------------------------------------------
    def list_evaluations(self, actor: dict, employee_id: str) -> list[dict]:
        employee = self._employee_in_tenant(actor, employee_id)
        if not authz.can_view_evaluations(actor, employee):
            raise Forbidden()
        return self.repo.evaluations_for(employee["id"])

    def create_evaluation(
        self, actor: dict, employee_id: str, period: str, score: int, comment: str, tenant_id: str | None = None
    ) -> dict:
        employee = self._employee_in_tenant(actor, employee_id)
        if tenant_id is not None and tenant_id != actor["tenant_id"]:
            raise Forbidden()
        if not authz.can_create_evaluation(actor, employee):
            raise Forbidden()
        return self.repo.create_evaluation(actor["tenant_id"], employee["id"], period, score, comment, actor["id"])

    def update_evaluation(
        self,
        actor: dict,
        evaluation_id: str,
        score: int | None = None,
        comment: str | None = None,
        tenant_id: str | None = None,
        employee_id: str | None = None,
    ) -> dict:
        evaluation = self._evaluation_in_tenant(actor, evaluation_id)
        # Ownership fields are immutable: sending a different value is an attempt to move the record.
        if tenant_id is not None and tenant_id != evaluation["tenant_id"]:
            raise Forbidden()
        if employee_id is not None and employee_id != evaluation["employee_id"]:
            raise Forbidden()
        employee = self.repo.get_user(evaluation["employee_id"])
        if not authz.can_update_evaluation(actor, employee):
            raise Forbidden()
        return self.repo.update_evaluation(
            evaluation_id,
            evaluation["score"] if score is None else score,
            evaluation["comment"] if comment is None else comment,
            actor["id"],
        )
