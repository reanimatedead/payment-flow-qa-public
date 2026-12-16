"""Unit tests for the employee-name search in hr_app.repo (guards the fix in docs/perf_search_slowdown.md)."""
import pytest

from hr_app.repo import USER_COLUMNS, Repo, like_prefix


@pytest.fixture
def repo():
    r = Repo()  # in-memory
    t = r.create_tenant("架空株式会社")
    for name in ("社員0001", "社員0002", "社員0010", "100%達成", "a_b", "axb", "Smith", "smithers"):
        r.create_user(t, name, "employee")
    return r, t


def names(rows):
    return [u["name"] for u in rows]


def test_prefix_search(repo):
    r, t = repo
    assert names(r.list_users(t, "社員000")) == ["社員0001", "社員0002"]


def test_percent_and_underscore_typed_by_a_user_are_literal(repo):
    r, t = repo
    assert r.list_users(t, "%") == []                       # used to return the whole company
    assert names(r.list_users(t, "100%")) == ["100%達成"]
    assert names(r.list_users(t, "a_")) == ["a_b"]          # "_" no longer matches "axb"


def test_ascii_search_stays_case_insensitive(repo):
    r, t = repo
    assert names(r.list_users(t, "smith")) == ["Smith", "smithers"]


@pytest.mark.parametrize("text, pattern", [("社員", "社員%"), ("1%", "1\\%%"), ("a_", "a\\_%"), ("x\\", "x\\\\%")])
def test_like_prefix_escaping(text, pattern):
    assert like_prefix(text) == pattern


def test_search_uses_the_nocase_index_not_a_tenant_scan(repo):
    """The performance fix itself: the plan must range-search the index on (tenant_id, name)."""
    r, t = repo
    sql = f"SELECT {USER_COLUMNS} FROM users WHERE tenant_id = ? AND name LIKE ? ESCAPE '\\' ORDER BY name"
    plan = " | ".join(row[3] for row in r._db.execute("EXPLAIN QUERY PLAN " + sql, (t, like_prefix("社員"))))
    assert "ix_users_tenant_name_nocase" in plan and "name>?" in plan, plan
