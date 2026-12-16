"""Builds two fresh, fictitious companies (tenants A and B) for one test.

Every name and comment carries a random tag, so a test can search a response for any other
person's data and be sure a hit is a real leak — even when other pytest-xdist workers are
writing their own companies into the same database file at the same time.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from hr_app.repo import Repo

PERIOD = "2026H2"

# key: (display name, role, manager key, department). All names are fictitious.
PEOPLE = {
    "admin": ("管理 一郎", "admin", None, "情報システム"),
    "hr": ("人事 花子", "hr", None, "人事"),
    "mgr": ("上長 次郎", "manager", None, "営業1課"),
    "rep": ("部下 三郎", "employee", "mgr", "営業1課"),
    "rep2": ("部下 四郎", "employee", "mgr", "営業1課"),
    "other_mgr": ("別課長 五郎", "manager", None, "営業2課"),
    "outsider": ("別課員 六子", "employee", "other_mgr", "営業2課"),
}
EVALUATED = ("hr", "mgr", "rep", "rep2", "other_mgr", "outsider")  # admin has no evaluation


@dataclass
class World:
    tag: str
    tenants: dict[str, str] = field(default_factory=dict)  # "A" -> tenant id
    users: dict[str, dict] = field(default_factory=dict)  # "A.rep" -> user row
    tokens: dict[str, str] = field(default_factory=dict)  # "A.rep" -> bearer token
    evaluations: dict[str, dict] = field(default_factory=dict)  # "A.rep" -> evaluation row

    def headers(self, key: str) -> dict:
        return {"Authorization": f"Bearer {self.tokens[key]}"}

    def keys(self, tenant: str | None = None) -> list[str]:
        return [k for k in self.users if tenant is None or k.startswith(f"{tenant}.")]

    def name(self, key: str) -> str:
        return self.users[key]["name"]

    def comment(self, key: str) -> str:
        return self.evaluations[key]["comment"]

    def all_markers(self) -> dict[str, str]:
        """Every person-identifying string in the world: {marker: description}."""
        markers = {self.name(k): f"name of {k}" for k in self.users}
        markers.update({self.comment(k): f"evaluation comment of {k}" for k in self.evaluations})
        for k in self.keys("B"):
            markers[self.users[k]["id"]] = f"id of {k}"
        return markers


def build_world(repo: Repo) -> World:
    world = World(tag=uuid.uuid4().hex[:8])
    for tenant in ("A", "B"):
        tenant_id = repo.create_tenant(f"架空株式会社{tenant}-{world.tag}")
        world.tenants[tenant] = tenant_id
        for key, (name, role, manager_key, dept) in PEOPLE.items():
            manager_id = world.users[f"{tenant}.{manager_key}"]["id"] if manager_key else None
            user, token = repo.create_user(tenant_id, f"{name}-{tenant}{world.tag}", role, manager_id, dept)
            world.users[f"{tenant}.{key}"] = user
            world.tokens[f"{tenant}.{key}"] = token
        evaluator = world.users[f"{tenant}.hr"]["id"]
        for key in EVALUATED:
            employee = world.users[f"{tenant}.{key}"]
            world.evaluations[f"{tenant}.{key}"] = repo.create_evaluation(
                tenant_id, employee["id"], PERIOD, 3, f"評価コメント:{tenant}.{key}:{world.tag}", evaluator
            )
    return world
