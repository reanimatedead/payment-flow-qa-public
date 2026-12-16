"""Payment gateway adapters.

The checkout service talks to a gateway through a small interface so that the
same business rules can be tested against:

* ``FakeGateway``  - in-memory, deterministic, simulates declines (unit + E2E tests)
* ``StripeGateway`` - real Stripe API shape; pointed at ``stripe-mock`` in CI
  (contract tests). No real account, card number or money is ever used.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Protocol


class PaymentDeclined(Exception):
    """The card was refused by the issuer/gateway."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Charge:
    id: str
    amount: int
    currency: str
    brand: str = "unknown"


class GatewayTimeout(Exception):
    """The request may or may not have been executed (network error / timeout)."""


class IdempotencyError(Exception):
    """Same idempotency key reused with different parameters (Stripe returns 400 for this)."""


@dataclass(frozen=True)
class Refund:
    id: str
    charge_id: str
    amount: int


class PaymentGateway(Protocol):
    def charge(self, amount: int, currency: str, payment_method: str, idempotency_key: str) -> Charge: ...

    def refund(self, charge_id: str, amount: int) -> Refund: ...


# Test payment methods follow Stripe's published test-token naming so the same
# test data reads naturally against either gateway.
DECLINE_CODES = {
    "pm_card_chargeDeclined": "card_declined",
    "pm_card_chargeDeclinedInsufficientFunds": "insufficient_funds",
    "pm_card_chargeDeclinedExpiredCard": "expired_card",
}


# Card brands are detected from the test token, the same way Stripe's test
# tokens encode the brand (pm_card_visa, pm_card_mastercard, ...).
CARD_BRANDS = {"pm_card_visa": "visa", "pm_card_mastercard": "mastercard"}


class FakeGateway:
    """Deterministic in-memory gateway.

    Honours idempotency keys the way Stripe does: the same key returns the
    original charge instead of charging twice.
    """

    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self._by_key: dict[str, tuple[tuple, Charge]] = {}
        self.charges: list[Charge] = []
        self.refunds: list[Refund] = []
        self.timeout_after_next_charge = False  # simulate: charged, but the response was lost

    def charge(self, amount: int, currency: str, payment_method: str, idempotency_key: str) -> Charge:
        request = (amount, currency, payment_method)
        if idempotency_key in self._by_key:
            seen_request, seen_charge = self._by_key[idempotency_key]
            if seen_request != request:
                raise IdempotencyError("Idempotency key reused with different parameters")
            return seen_charge
        if payment_method in DECLINE_CODES:
            raise PaymentDeclined(DECLINE_CODES[payment_method])
        brand = CARD_BRANDS.get(payment_method)
        if brand is None:
            raise PaymentDeclined("unsupported_payment_method")
        c = Charge(id=f"ch_fake_{next(self._ids)}", amount=amount, currency=currency, brand=brand)
        self._by_key[idempotency_key] = (request, c)
        self.charges.append(c)
        if self.timeout_after_next_charge:
            self.timeout_after_next_charge = False
            raise GatewayTimeout("connection reset after the charge was created")
        return c

    def refund(self, charge_id: str, amount: int) -> Refund:
        if charge_id not in {c.id for c in self.charges}:
            raise ValueError(f"No such charge: {charge_id}")  # like Stripe's resource_missing
        r = Refund(id=f"re_fake_{next(self._ids)}", charge_id=charge_id, amount=amount)
        self.refunds.append(r)
        return r


class StripeGateway:
    """Adapter over the official ``stripe`` SDK.

    ``api_base`` lets CI point it at stripe-mock (http://localhost:12111).
    """

    def __init__(self, api_key: str = "sk_test_123", api_base: str | None = None) -> None:
        import stripe

        self._stripe = stripe
        stripe.api_key = api_key
        if api_base:
            stripe.api_base = api_base

    def charge(self, amount: int, currency: str, payment_method: str, idempotency_key: str) -> Charge:
        try:
            pi = self._stripe.PaymentIntent.create(
                amount=amount,
                currency=currency,
                payment_method=payment_method,
                confirm=True,
                automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
                idempotency_key=idempotency_key,
            )
        except self._stripe.CardError as e:  # pragma: no cover - not reachable on stripe-mock
            raise PaymentDeclined(e.code or "card_declined") from e
        return Charge(id=pi["id"], amount=int(pi["amount"]), currency=str(pi["currency"]))

    def refund(self, charge_id: str, amount: int) -> Refund:
        r = self._stripe.Refund.create(payment_intent=charge_id, amount=amount)
        return Refund(id=r["id"], charge_id=charge_id, amount=int(r["amount"]))
