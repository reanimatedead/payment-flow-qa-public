"""Browser E2E tests (Playwright) against the running app with the fake gateway."""
import socket
import threading
import time

import pytest
import uvicorn
from playwright.sync_api import Page, expect

import app.main as main
from app.gateway import FakeGateway
from app.service import CheckoutService

pytestmark = pytest.mark.e2e


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    gw = FakeGateway()
    main.service = CheckoutService(gw)
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", gw
    srv.should_exit = True
    t.join(5)


def test_tc25_successful_purchase_shows_completion(page: Page, server):
    url, _ = server
    page.goto(url)
    page.get_by_test_id("pay-button").click()
    expect(page.get_by_test_id("result")).to_have_text("支払い完了")
    expect(page.get_by_test_id("pay-button")).to_be_disabled()


def test_tc26_declined_card_shows_error_and_allows_retry(page: Page, server):
    url, _ = server
    page.goto(url)
    page.get_by_test_id("payment-method").select_option("pm_card_chargeDeclined")
    page.get_by_test_id("pay-button").click()
    expect(page.get_by_test_id("result")).to_contain_text("card_declined")
    expect(page.get_by_test_id("pay-button")).to_be_enabled()
    page.get_by_test_id("payment-method").select_option("pm_card_visa")
    page.get_by_test_id("pay-button").click()
    expect(page.get_by_test_id("result")).to_have_text("支払い完了")


def test_tc27_rapid_double_click_charges_once(page: Page, server):
    url, gw = server
    before = len(gw.charges)
    page.goto(url)
    page.get_by_test_id("pay-button").dblclick()
    expect(page.get_by_test_id("result")).to_have_text("支払い完了")
    assert len(gw.charges) == before + 1


def test_tc47_mastercard_purchase_shows_completion(page: Page, server):
    url, gw = server
    page.goto(url)
    page.get_by_test_id("payment-method").select_option("pm_card_mastercard")
    page.get_by_test_id("pay-button").click()
    expect(page.get_by_test_id("result")).to_have_text("支払い完了")
    assert gw.charges[-1].brand == "mastercard"
