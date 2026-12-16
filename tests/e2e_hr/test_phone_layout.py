"""The HR screen on a phone: run by .github/workflows/ui_devices.yml with --device "iPhone SE" etc.,
and on desktop by hr_qa_ci.yml, so the same checks hold at every width.

Sizes come from published guidance, not taste:
- WCAG 2.2 SC 2.5.8 Target Size (Minimum, AA): 24 x 24 CSS px
  https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html
- Apple: controls of at least 44 x 44 points so they can be tapped accurately
  https://developer.apple.com/design/tips
This test uses 44 px, which meets both. Measured before the fix (2026-12-16, iPhone SE 320 px):
the "見る" button was 32 px wide and broke onto two lines; buttons were 25-33 px tall.
"""
from playwright.sync_api import Page, expect

from .test_hr_ui import _login

MIN_TARGET = 44  # CSS px


def _company(repo):
    tenant = repo.create_tenant("架空株式会社スマホ")
    _, token = repo.create_user(tenant, "人事 スマホ", "hr", None, "人事部 採用・労務グループ")
    for i in range(60):  # long names and departments, more than one page
        repo.create_user(tenant, f"社員テスト長い名前の例{i:03d}", "employee", None, "営業本部 第一営業部 法人営業課")
    return token


def _press(page: Page, locator) -> None:
    """Tap on touch devices (a click would only synthesise mouse events), click elsewhere."""
    if page.evaluate("navigator.maxTouchPoints > 0"):
        locator.tap()
    else:
        locator.click()


def test_screen_fits_the_width_and_buttons_are_big_enough(page: Page, server):
    url, repo = server
    _login(page, url, _company(repo))
    rows = page.get_by_test_id("employees").locator("tr")
    expect(rows).to_have_count(50)

    # No sideways scrolling: the page is never wider than the screen.
    width, screen = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
    assert width <= screen, f"page is {width}px wide on a {screen}px screen"

    # Every visible button is at least 44 x 44 and its label stays on one line.
    sizes = page.evaluate(
        """() => [...document.querySelectorAll('button')].filter(b => b.offsetParent !== null).map(b => {
             const r = b.getBoundingClientRect(), t = document.createRange();
             t.selectNodeContents(b);
             const lines = new Set([...t.getClientRects()].map(x => Math.round(x.top))).size;
             return {label: b.textContent.trim(), w: Math.round(r.width), h: Math.round(r.height), lines};
           })"""
    )
    small = [s for s in sizes if s["w"] < MIN_TARGET or s["h"] < MIN_TARGET]
    assert not small, f"buttons under {MIN_TARGET}px: {small[:5]}"
    wrapped = [s for s in sizes if s["lines"] > 1]
    assert not wrapped, f"button labels broken over lines: {wrapped[:5]}"

    # Column headers stay on one line (the first CSS fix let "ロール" stack one character per line).
    stacked = page.evaluate(
        """() => [...document.querySelectorAll('th')].filter(th => {
             const t = document.createRange(); t.selectNodeContents(th);
             return new Set([...t.getClientRects()].map(x => Math.round(x.top))).size > 1;
           }).map(th => th.textContent)"""
    )
    assert not stacked, f"headers broken over lines: {stacked}"

    # The controls work by touch: next page, then open an evaluation from the list.
    _press(page, page.get_by_test_id("more"))
    expect(rows).to_have_count(61)
    _press(page, rows.first.locator("button"))
    expect(page.get_by_test_id("evaluation-status")).not_to_have_text("")
