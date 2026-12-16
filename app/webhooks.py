"""Webhook handling: the payment provider tells us the final result later.

Follows Stripe's documented signature scheme (``Stripe-Signature: t=<unix>,v1=<hex>``
where v1 = HMAC-SHA256(secret, f"{t}.{payload}")). Compatibility is checked in the
tests against the official ``stripe`` library, in both directions.

Rules tested:
* reject a missing, malformed, wrong or tampered signature
* reject a correctly signed but old event (replay), 300 s tolerance as in Stripe's SDK
* process each event id once (providers retry delivery)
* events can arrive out of order: a late "payment_failed" never downgrades a paid order
"""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time

from .service import CheckoutError, CheckoutService, OrderStatus

TOLERANCE_SECONDS = 300


def sign(payload: str, secret: str, timestamp: int | None = None) -> str:
    t = int(time.time()) if timestamp is None else timestamp
    mac = hmac.new(secret.encode(), f"{t}.{payload}".encode(), hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def verify(payload: str, header: str, secret: str, now: float | None = None) -> dict:
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        t = int(parts["t"])
        candidates = [v for k, v in (i.split("=", 1) for i in header.split(",")) if k == "v1"]
    except (ValueError, KeyError):
        raise CheckoutError("bad_signature_header", "Malformed signature header") from None
    expected = hmac.new(secret.encode(), f"{t}.{payload}".encode(), hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, c) for c in candidates):
        raise CheckoutError("bad_signature", "Signature does not match")
    if abs((time.time() if now is None else now) - t) > TOLERANCE_SECONDS:
        raise CheckoutError("stale_event", "Event timestamp outside tolerance")
    return json.loads(payload)


class WebhookHandler:
    def __init__(self, service: CheckoutService, secret: str) -> None:
        self.service = service
        self.secret = secret
        self._seen: set[str] = set()
        self._guard = threading.Lock()
        self.log: list[str] = []

    def _order_for(self, payment_intent_id: str):
        for o in self.service.orders.values():
            if o.charge_id == payment_intent_id:
                return o
        raise CheckoutError("unknown_payment", "No order for this payment")

    def handle(self, payload: str, header: str, now: float | None = None) -> str:
        event = verify(payload, header, self.secret, now)
        with self._guard:
            if event["id"] in self._seen:
                return "duplicate_ignored"
            self._seen.add(event["id"])
        obj = event["data"]["object"]
        etype = event["type"]
        order = self._order_for(obj["id"])

        if etype == "payment_intent.succeeded":
            if obj["amount"] != order.amount:
                self.log.append(f"amount mismatch on {order.id}")
                raise CheckoutError("amount_mismatch", "Webhook amount differs from order")
            if order.status is OrderStatus.PENDING:
                order.status = OrderStatus.PAID
            return order.status.value
        if etype == "payment_intent.payment_failed":
            # Out-of-order delivery: never downgrade an order that is already paid/refunded.
            if order.status is OrderStatus.PENDING:
                order.attempts.append(obj.get("last_payment_error", {}).get("code", "failed"))
            return order.status.value
        if etype == "charge.refunded":
            refunded = obj["amount_refunded"]
            if refunded > order.amount:
                raise CheckoutError("over_refund", "Provider reports more refunded than paid")
            order.refunded = max(order.refunded, refunded)  # events may arrive out of order
            order.status = (OrderStatus.REFUNDED if order.refunded == order.amount
                            else OrderStatus.PARTIALLY_REFUNDED)
            return order.status.value
        return "ignored"
