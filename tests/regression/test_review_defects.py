"""Regression tests for defects found in self-review (D-01, D-02).

Written first, watched fail against the original code, then fixed.
"""
import threading
import time

import pytest

from app.gateway import FakeGateway
from app.service import CheckoutError, CheckoutService


class SlowGateway(FakeGateway):
    def charge(self, *a, **k):
        time.sleep(0.05)  # widen the race window
        return super().charge(*a, **k)


def test_d01_tc48_idempotency_key_reused_for_another_order_is_rejected():
    gw = FakeGateway()
    svc = CheckoutService(gw)
    a, b = svc.create_order(3000), svc.create_order(3000)
    svc.pay(a.id, "pm_card_visa", "k")
    with pytest.raises(CheckoutError) as e:
        svc.pay(b.id, "pm_card_visa", "k")
    assert e.value.code == "idempotency_key_reused"
    assert b.charge_id is None and b.status.value == "pending"


def test_d01_tc49_gateway_rejects_same_key_with_different_parameters():
    gw = FakeGateway()
    gw.charge(3000, "jpy", "pm_card_visa", "k")
    with pytest.raises(Exception) as e:
        gw.charge(5000, "jpy", "pm_card_visa", "k")
    assert "idempotency" in str(e.value).lower()


@pytest.mark.parametrize("same_key", [False, True])
def test_d02_tc50_concurrent_pay_requests_charge_once(same_key):
    gw = SlowGateway()
    svc = CheckoutService(gw)
    o = svc.create_order(3000)
    errors = []

    def attempt(i):
        try:
            svc.pay(o.id, "pm_card_visa", "same" if same_key else f"key-{i}")
        except CheckoutError as e:
            errors.append(e.code)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(gw.charges) == 1
    assert o.status.value == "paid"
    assert set(errors) <= {"already_paid"}
