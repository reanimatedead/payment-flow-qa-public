"""Browser checks (Playwright) for the most visible authorization rules.

Not marked `e2e` on purpose: the existing CI runs `pytest -m e2e` for the checkout app only.
These run from .github/workflows/hr_qa_ci.yml with `pytest tests/e2e_hr`.
"""

import pytest
from playwright.sync_api import Page, expect

from tests.authz.world import build_world


@pytest.fixture
def world(server):
    return build_world(server[1])


def _login(page: Page, url: str, token: str) -> None:
    page.goto(f"{url}/ui")
    page.get_by_test_id("token").fill(token)
    page.get_by_test_id("login").click()
    expect(page.get_by_test_id("me")).to_have_text("ログイン済み")


def test_manager_sees_only_own_team_in_list(page: Page, server, world):
    url, _ = server
    _login(page, url, world.tokens["A.mgr"])
    rows = page.get_by_test_id("employees").locator("tr")
    expect(rows).to_have_count(3)
    visible = ("A.mgr", "A.rep", "A.rep2")
    for key in visible:
        expect(page.get_by_test_id("employees")).to_contain_text(world.name(key))
    # Everyone else -- same company outside the team, and every person of company B -- is absent.
    for key in world.users:
        if key not in visible:
            expect(page.locator("body")).not_to_contain_text(world.name(key))


def test_manager_cannot_open_non_report_evaluation(page: Page, server, world):
    url, _ = server
    _login(page, url, world.tokens["A.mgr"])
    # Direct ID entry (what a curious user would try after guessing an ID).
    page.get_by_test_id("employee-id").fill(world.users["A.outsider"]["id"])
    page.get_by_test_id("open-evaluations").click()
    expect(page.get_by_test_id("evaluation-status")).to_have_text("閲覧権限がありません")
    expect(page.get_by_test_id("evaluations").locator("li")).to_have_count(0)
    expect(page.locator("body")).not_to_contain_text(world.comment("A.outsider"))
    # Control: the same screen does show a direct report's evaluation -- and only that one.
    page.locator(f'tr[data-employee-id="{world.users["A.rep"]["id"]}"] button').click()
    expect(page.get_by_test_id("evaluation-status")).to_have_text("表示中")
    expect(page.get_by_test_id("evaluations").locator("li")).to_have_count(1)
    expect(page.get_by_test_id("evaluations")).to_contain_text(world.comment("A.rep"))
    for key in world.evaluations:
        if key != "A.rep":
            expect(page.locator("body")).not_to_contain_text(world.comment(key))


def test_other_company_employee_is_not_found(page: Page, server, world):
    url, _ = server
    _login(page, url, world.tokens["A.hr"])
    page.get_by_test_id("employee-id").fill(world.users["B.rep"]["id"])
    page.get_by_test_id("open-evaluations").click()
    expect(page.get_by_test_id("evaluation-status")).to_have_text("見つかりません")
    expect(page.get_by_test_id("employees").locator("tr")).to_have_count(len(world.keys("A")))
    expect(page.get_by_test_id("evaluations").locator("li")).to_have_count(0)
    # Nothing of company B anywhere on the page (the HR list shows all of company A only).
    for key in world.keys("B"):
        expect(page.locator("body")).not_to_contain_text(world.name(key))
    for key in world.evaluations:
        if key.startswith("B."):
            expect(page.locator("body")).not_to_contain_text(world.comment(key))


def test_hr_list_arrives_in_pages(page: Page, server):
    """A large company: the first screen shows 50 people, "もっと見る" adds the rest, then disappears."""
    url, repo = server
    tenant = repo.create_tenant("架空株式会社ページ")
    _, hr_token = repo.create_user(tenant, "人事 ページ", "hr", None, "人事")
    for i in range(69):
        repo.create_user(tenant, f"社員ページ{i:03d}", "employee", None, "営業")
    _login(page, url, hr_token)
    rows = page.get_by_test_id("employees").locator("tr")
    expect(rows).to_have_count(50)
    more = page.get_by_test_id("more")
    expect(more).to_be_visible()
    more.click()
    expect(rows).to_have_count(70)
    expect(more).to_be_hidden()
    ids = rows.evaluate_all("rs => rs.map(r => r.dataset.employeeId)")
    assert len(ids) == len(set(ids)) == 70


def _big_company(repo, n, prefix):
    tenant = repo.create_tenant(f"架空株式会社{prefix}")
    _, hr_token = repo.create_user(tenant, f"人事 {prefix}", "hr", None, "人事")
    for i in range(n):
        repo.create_user(tenant, f"{prefix}{i:03d}", "employee", None, "営業")
    return hr_token


def test_double_click_on_more_does_not_duplicate_rows(page: Page, server):
    """Found by review (2026-12-16): two clicks before the page arrived appended it twice."""
    url, repo = server
    _login(page, url, _big_company(repo, 149, "連打"))
    rows = page.get_by_test_id("employees").locator("tr")
    expect(rows).to_have_count(50)
    page.evaluate("() => { const b = document.querySelector('[data-testid=more]'); b.click(); b.click(); }")
    expect(rows).to_have_count(100)
    page.wait_for_timeout(500)  # give a second (wrong) append time to land, if there were one
    ids = rows.evaluate_all("rs => rs.map(r => r.dataset.employeeId)")
    assert len(ids) == len(set(ids)) == 100


def test_failed_page_load_says_so_and_can_retry(page: Page, server):
    url, repo = server
    _login(page, url, _big_company(repo, 69, "失敗"))
    rows = page.get_by_test_id("employees").locator("tr")
    expect(rows).to_have_count(50)
    page.route("**/api/employees?offset=50", lambda route: route.abort())
    page.get_by_test_id("more").click()
    expect(page.get_by_test_id("list-status")).to_contain_text("読み込みに失敗しました")
    expect(page.get_by_test_id("more")).to_be_visible()  # still there to retry
    page.unroute("**/api/employees?offset=50")
    page.get_by_test_id("more").click()
    expect(rows).to_have_count(70)
    expect(page.get_by_test_id("list-status")).to_have_text("")


def test_search_box_narrows_the_list(page: Page, server):
    url, repo = server
    _login(page, url, _big_company(repo, 120, "検索"))
    page.get_by_test_id("search").fill("検索11")
    page.get_by_test_id("search-button").click()
    rows = page.get_by_test_id("employees").locator("tr")
    expect(rows).to_have_count(10)  # 検索110..119
    expect(page.get_by_test_id("more")).to_be_hidden()


def test_late_answer_from_an_earlier_login_is_dropped(page: Page, server, world):
    """Found by review (2026-12-16): log in as hr, then quickly as a manager. If hr's list arrives
    last, it must not be appended under the manager's session. The hr answer is delayed on purpose."""
    url, _ = server
    hr, mgr = world.tokens["A.hr"], world.tokens["A.mgr"]
    page.add_init_script(
        "const f = window.fetch; window.fetch = async (u, o) => {"
        f" const slow = o && o.headers && o.headers.Authorization === 'Bearer {hr}';"
        " if (slow) await new Promise(r => setTimeout(r, 800));"
        " return f(u, o); };"
    )
    page.goto(f"{url}/ui")
    page.get_by_test_id("token").fill(hr)
    page.get_by_test_id("login").click()
    page.get_by_test_id("token").fill(mgr)
    page.get_by_test_id("login").click()
    rows = page.get_by_test_id("employees").locator("tr")
    expect(rows).to_have_count(3)  # the manager's team
    page.wait_for_timeout(1200)  # hr's slow answer arrives during this wait
    expect(rows).to_have_count(3)
    expect(page.get_by_test_id("employees")).not_to_contain_text(world.name("A.outsider"))
