"""Business-rule tests for the checkout service (fast, no network).

Test IDs (TC-xx) map to the test-case table in README.md.
"""
import pytest

from app.gateway import FakeGateway
from app.service import MAX_AMOUNT_JPY, CheckoutError, CheckoutService, OrderStatus


@pytest.fixture
def gw():
    return FakeGateway()


@pytest.fixture
def svc(gw):
    return CheckoutService(gw)


def paid_order(svc, amount=3000):
    o = svc.create_order(amount)
    return svc.pay(o.id, "pm_card_visa", f"key-{o.id}")


# --- Order creation: boundary values -------------------------------------------------
@pytest.mark.parametrize("amount", [1, 3000, MAX_AMOUNT_JPY])
def test_tc01_valid_amount_boundaries_accepted(svc, amount):
    assert svc.create_order(amount).status is OrderStatus.PENDING


@pytest.mark.parametrize("amount", [0, -1, MAX_AMOUNT_JPY + 1])
def test_tc02_invalid_amount_boundaries_rejected(svc, amount):
    with pytest.raises(CheckoutError) as e:
        svc.create_order(amount)
    assert e.value.code == "invalid_amount"


@pytest.mark.parametrize("amount", [100.5, "3000", True])
def test_tc03_non_integer_yen_rejected(svc, amount):
    with pytest.raises(CheckoutError):
        svc.create_order(amount)


def test_tc04_unsupported_currency_rejected(svc):
    with pytest.raises(CheckoutError) as e:
        svc.create_order(3000, "usd")
    assert e.value.code == "unsupported_currency"


# --- Payment ---------------------------------------------------------------------------
def test_tc05_successful_payment_marks_order_paid_and_charges_exact_amount(svc, gw):
    o = paid_order(svc, 3000)
    assert o.status is OrderStatus.PAID
    assert [c.amount for c in gw.charges] == [3000]


@pytest.mark.parametrize("pm,code", [
    ("pm_card_chargeDeclined", "card_declined"),
    ("pm_card_chargeDeclinedInsufficientFunds", "insufficient_funds"),
    ("pm_card_chargeDeclinedExpiredCard", "expired_card"),
])
def test_tc06_declined_card_leaves_order_pending_and_charges_nothing(svc, gw, pm, code):
    o = svc.create_order(3000)
    with pytest.raises(CheckoutError) as e:
        svc.pay(o.id, pm, "k1")
    assert e.value.code == code
    assert o.status is OrderStatus.PENDING
    assert gw.charges == []


def test_tc07_retry_with_another_card_after_decline_succeeds(svc, gw):
    o = svc.create_order(3000)
    with pytest.raises(CheckoutError):
        svc.pay(o.id, "pm_card_chargeDeclined", "attempt-1")
    svc.pay(o.id, "pm_card_visa", "attempt-2")
    assert o.status is OrderStatus.PAID
    assert o.attempts == ["card_declined"]
    assert len(gw.charges) == 1


def test_tc08_double_submit_same_key_charges_once(svc, gw):
    o = svc.create_order(3000)
    svc.pay(o.id, "pm_card_visa", "same-key")
    again = svc.pay(o.id, "pm_card_visa", "same-key")  # double click / network retry
    assert again.status is OrderStatus.PAID
    assert len(gw.charges) == 1


def test_tc09_paying_a_paid_order_with_new_key_is_rejected(svc, gw):
    o = paid_order(svc)
    with pytest.raises(CheckoutError) as e:
        svc.pay(o.id, "pm_card_visa", "different-key")
    assert e.value.code == "already_paid"
    assert len(gw.charges) == 1


def test_tc10_missing_idempotency_key_rejected(svc):
    o = svc.create_order(3000)
    with pytest.raises(CheckoutError) as e:
        svc.pay(o.id, "pm_card_visa", "")
    assert e.value.code == "missing_idempotency_key"


def test_tc11_unknown_order(svc):
    with pytest.raises(CheckoutError) as e:
        svc.pay("ord_404", "pm_card_visa", "k")
    assert e.value.code == "not_found"


def test_tc12_gateway_amount_mismatch_is_not_marked_paid(svc):
    class WrongAmountGateway(FakeGateway):
        def charge(self, amount, currency, payment_method, idempotency_key):
            return super().charge(amount - 1, currency, payment_method, idempotency_key)

    s = CheckoutService(WrongAmountGateway())
    o = s.create_order(3000)
    with pytest.raises(CheckoutError) as e:
        s.pay(o.id, "pm_card_visa", "k")
    assert e.value.code == "amount_mismatch"
    assert o.status is OrderStatus.PENDING


# --- Refund ----------------------------------------------------------------------------
def test_tc13_full_refund(svc, gw):
    o = svc.refund(paid_order(svc).id)
    assert o.status is OrderStatus.REFUNDED
    assert [r.amount for r in gw.refunds] == [3000]


def test_tc14_partial_refunds_add_up_to_full(svc):
    o = paid_order(svc, 3000)
    svc.refund(o.id, 1000)
    assert o.status is OrderStatus.PARTIALLY_REFUNDED
    svc.refund(o.id, 2000)
    assert o.status is OrderStatus.REFUNDED


def test_tc15_over_refund_rejected(svc, gw):
    o = paid_order(svc, 3000)
    svc.refund(o.id, 2500)
    with pytest.raises(CheckoutError) as e:
        svc.refund(o.id, 501)
    assert e.value.code == "over_refund"
    assert sum(r.amount for r in gw.refunds) == 2500


def test_tc16_refund_of_unpaid_order_rejected(svc):
    o = svc.create_order(3000)
    with pytest.raises(CheckoutError) as e:
        svc.refund(o.id)
    assert e.value.code == "not_paid"


@pytest.mark.parametrize("amount", [0, -100])
def test_tc17_non_positive_refund_rejected(svc, amount):
    o = paid_order(svc)
    with pytest.raises(CheckoutError) as e:
        svc.refund(o.id, amount)
    assert e.value.code == "invalid_amount"
