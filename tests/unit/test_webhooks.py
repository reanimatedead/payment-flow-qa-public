"""Webhook tests (TC-51 - TC-60). Signature scheme cross-checked with the official stripe SDK."""
import json
import time

import pytest
import stripe

from app.gateway import FakeGateway
from app.service import CheckoutError, CheckoutService, OrderStatus
from app.webhooks import TOLERANCE_SECONDS, WebhookHandler, sign, verify

SECRET = "whsec_test_secret"


def event(eid, etype, obj):
    return json.dumps({"id": eid, "type": etype, "data": {"object": obj}})


@pytest.fixture
def env():
    svc = CheckoutService(FakeGateway())
    o = svc.create_order(3000)
    svc.pay(o.id, "pm_card_visa", "k")
    return svc, o, WebhookHandler(svc, SECRET)


# --- Signature ------------------------------------------------------------------------
def test_tc51_our_signature_is_accepted_by_official_stripe_sdk():
    payload = event("evt_1", "payment_intent.succeeded", {"id": "pi_1", "amount": 3000})
    header = sign(payload, SECRET)
    ev = stripe.Webhook.construct_event(payload, header, SECRET)
    assert ev["id"] == "evt_1"


def test_tc52_header_built_like_stripe_docs_is_accepted_by_our_verifier():
    payload = event("evt_2", "payment_intent.succeeded", {"id": "pi_1", "amount": 3000})
    t = int(time.time())
    v1 = stripe.WebhookSignature._compute_signature(f"{t}.{payload}", SECRET)
    assert verify(payload, f"t={t},v1={v1}", SECRET)["id"] == "evt_2"


@pytest.mark.parametrize("mutate", ["tamper_payload", "wrong_secret", "garbage_header"])
def test_tc53_bad_signatures_are_rejected(mutate):
    payload = event("evt_3", "payment_intent.succeeded", {"id": "pi_1", "amount": 3000})
    header = sign(payload, SECRET)
    if mutate == "tamper_payload":
        payload = payload.replace("3000", "1")
    if mutate == "wrong_secret":
        header = sign(payload, "whsec_other")
    if mutate == "garbage_header":
        header = "nonsense"
    with pytest.raises(CheckoutError) as e:
        verify(payload, header, SECRET)
    assert e.value.code in {"bad_signature", "bad_signature_header"}


def test_tc54_correctly_signed_but_old_event_is_rejected_as_replay():
    payload = event("evt_4", "payment_intent.succeeded", {"id": "pi_1", "amount": 3000})
    old = int(time.time()) - TOLERANCE_SECONDS - 1
    with pytest.raises(CheckoutError) as e:
        verify(payload, sign(payload, SECRET, old), SECRET)
    assert e.value.code == "stale_event"


# --- Processing -----------------------------------------------------------------------
def test_tc55_duplicate_delivery_is_processed_once(env):
    svc, o, wh = env
    p = event("evt_5", "charge.refunded", {"id": o.charge_id, "amount_refunded": 1000})
    assert wh.handle(p, sign(p, SECRET)) == "partially_refunded"
    assert wh.handle(p, sign(p, SECRET)) == "duplicate_ignored"
    assert o.refunded == 1000


def test_tc56_late_failed_event_does_not_downgrade_paid_order(env):
    svc, o, wh = env
    p = event("evt_6", "payment_intent.payment_failed",
              {"id": o.charge_id, "last_payment_error": {"code": "card_declined"}})
    assert wh.handle(p, sign(p, SECRET)) == "paid"
    assert o.status is OrderStatus.PAID


def test_tc57_refund_events_out_of_order_keep_the_larger_total(env):
    svc, o, wh = env
    full = event("evt_7b", "charge.refunded", {"id": o.charge_id, "amount_refunded": 3000})
    partial = event("evt_7a", "charge.refunded", {"id": o.charge_id, "amount_refunded": 1000})
    wh.handle(full, sign(full, SECRET))
    assert wh.handle(partial, sign(partial, SECRET)) == "refunded"
    assert o.refunded == 3000


def test_tc58_succeeded_event_with_wrong_amount_is_rejected(env):
    svc, o, wh = env
    p = event("evt_8", "payment_intent.succeeded", {"id": o.charge_id, "amount": 2999})
    with pytest.raises(CheckoutError) as e:
        wh.handle(p, sign(p, SECRET))
    assert e.value.code == "amount_mismatch"


def test_tc59_event_for_unknown_payment_is_rejected(env):
    svc, o, wh = env
    p = event("evt_9", "payment_intent.succeeded", {"id": "pi_unknown", "amount": 3000})
    with pytest.raises(CheckoutError) as e:
        wh.handle(p, sign(p, SECRET))
    assert e.value.code == "unknown_payment"


def test_tc60_refund_event_larger_than_paid_is_rejected(env):
    svc, o, wh = env
    p = event("evt_10", "charge.refunded", {"id": o.charge_id, "amount_refunded": 3001})
    with pytest.raises(CheckoutError) as e:
        wh.handle(p, sign(p, SECRET))
    assert e.value.code == "over_refund"
