"""Visa and Mastercard run through exactly the same rules (TC-28 - TC-31)."""
import pytest

from app.gateway import FakeGateway
from app.service import CheckoutError, CheckoutService, OrderStatus

BRANDS = [("pm_card_visa", "visa"), ("pm_card_mastercard", "mastercard")]


@pytest.fixture
def gw():
    return FakeGateway()


@pytest.fixture
def svc(gw):
    return CheckoutService(gw)


@pytest.mark.parametrize("pm,brand", BRANDS)
def test_tc28_each_brand_pays_and_is_recorded(svc, gw, pm, brand):
    o = svc.create_order(3000)
    svc.pay(o.id, pm, "k")
    assert o.status is OrderStatus.PAID
    assert gw.charges[0].brand == brand


@pytest.mark.parametrize("pm,brand", BRANDS)
def test_tc29_each_brand_double_submit_charges_once(svc, gw, pm, brand):
    o = svc.create_order(3000)
    svc.pay(o.id, pm, "same")
    svc.pay(o.id, pm, "same")
    assert len(gw.charges) == 1


@pytest.mark.parametrize("pm,brand", BRANDS)
def test_tc30_each_brand_partial_and_over_refund(svc, gw, pm, brand):
    o = svc.create_order(3000)
    svc.pay(o.id, pm, "k")
    svc.refund(o.id, 1000)
    with pytest.raises(CheckoutError) as e:
        svc.refund(o.id, 2001)
    assert e.value.code == "over_refund"


def test_tc31_unknown_payment_method_is_refused(svc, gw):
    o = svc.create_order(3000)
    with pytest.raises(CheckoutError) as e:
        svc.pay(o.id, "pm_card_unknownbrand", "k")
    assert e.value.code == "unsupported_payment_method"
    assert gw.charges == []
