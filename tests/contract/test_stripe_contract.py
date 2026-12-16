"""Contract tests: our StripeGateway sends requests the real Stripe API accepts.

Runs against stripe-mock (https://github.com/stripe/stripe-mock), which validates
requests against Stripe's OpenAPI spec. No real account, key or money involved.
stripe-mock is stateless, so business rules (declines, idempotency) are covered
by the unit tests; here we only check the API contract.
"""
import os
import socket

import pytest

from app.gateway import StripeGateway

MOCK = os.getenv("STRIPE_API_BASE", "http://localhost:12111")


def _mock_up() -> bool:
    host, port = MOCK.split("//")[1].split(":")
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, int(port))) == 0


pytestmark = [
    pytest.mark.contract,
    pytest.mark.skipif(not _mock_up(), reason="stripe-mock is not running"),
]


@pytest.fixture
def gw():
    return StripeGateway(api_base=MOCK)


@pytest.mark.parametrize("pm", ["pm_card_visa", "pm_card_mastercard"])
def test_tc22_charge_request_is_valid_for_stripe_api(gw, pm):
    c = gw.charge(3000, "jpy", pm, f"contract-key-{pm}")
    assert c.id.startswith("pi_")


def test_tc23_refund_request_is_valid_for_stripe_api(gw):
    c = gw.charge(3000, "jpy", "pm_card_visa", "contract-key-2")
    r = gw.refund(c.id, 1000)
    assert r.id.startswith("re_")


def test_tc24_invalid_request_is_rejected_by_api_schema():
    import stripe

    StripeGateway(api_base=MOCK)
    with pytest.raises(stripe.InvalidRequestError):
        stripe.PaymentIntent.create(amount="not-a-number", currency="jpy")
