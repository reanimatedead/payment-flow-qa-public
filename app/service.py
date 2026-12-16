"""Checkout business rules - the part the tests are really about."""
from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field
from enum import Enum

from .gateway import GatewayTimeout, IdempotencyError, PaymentDeclined, PaymentGateway

MAX_AMOUNT_JPY = 1_000_000  # business limit per order


class OrderStatus(str, Enum):
    PENDING = "pending"
    PAID = "paid"
    PARTIALLY_REFUNDED = "partially_refunded"
    REFUNDED = "refunded"


class CheckoutError(Exception):
    """Business-rule violation (maps to HTTP 4xx)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Order:
    id: str
    amount: int
    currency: str = "jpy"
    status: OrderStatus = OrderStatus.PENDING
    charge_id: str | None = None
    refunded: int = 0
    attempts: list[str] = field(default_factory=list)  # decline codes, in order

    @property
    def refundable(self) -> int:
        return self.amount - self.refunded if self.charge_id else 0


class CheckoutService:
    def __init__(self, gateway: PaymentGateway) -> None:
        self.gateway = gateway
        self.orders: dict[str, Order] = {}
        self._ids = itertools.count(1)
        self._paid_keys: dict[str, str] = {}  # idempotency key -> order id
        # Orders whose last charge attempt timed out: the outcome is unknown, so the
        # ONLY safe retry is with the same idempotency key (Stripe's documented guidance).
        self._in_doubt: dict[str, str] = {}  # order id -> idempotency key
        # One lock per order: two requests for the same order can never be in the
        # gateway at the same time (in a real system: a DB row lock / unique constraint).
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _lock_for(self, order_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(order_id, threading.Lock())

    def create_order(self, amount: int, currency: str = "jpy") -> Order:
        if currency != "jpy":
            raise CheckoutError("unsupported_currency", "Only JPY is supported")
        if not isinstance(amount, int) or isinstance(amount, bool):
            raise CheckoutError("invalid_amount", "Amount must be an integer number of yen")
        if amount < 1 or amount > MAX_AMOUNT_JPY:
            raise CheckoutError("invalid_amount", f"Amount must be between 1 and {MAX_AMOUNT_JPY}")
        order = Order(id=f"ord_{next(self._ids)}", amount=amount, currency=currency)
        self.orders[order.id] = order
        return order

    def get(self, order_id: str) -> Order:
        try:
            return self.orders[order_id]
        except KeyError:
            raise CheckoutError("not_found", "Order not found") from None

    def pay(self, order_id: str, payment_method: str, idempotency_key: str) -> Order:
        order = self.get(order_id)
        if not idempotency_key:
            raise CheckoutError("missing_idempotency_key", "Idempotency key is required")
        with self._lock_for(order_id):
            return self._pay_locked(order, payment_method, idempotency_key)

    def _pay_locked(self, order: Order, payment_method: str, idempotency_key: str) -> Order:
        order_id = order.id
        owner = self._paid_keys.get(idempotency_key)
        # Same key replayed (double click, network retry): return the same result, never charge twice.
        if owner == order_id:
            return order
        # A key already used for another order must never pay this one.
        if owner is not None:
            raise CheckoutError("idempotency_key_reused", "Idempotency key belongs to another order")
        if order.status != OrderStatus.PENDING:
            raise CheckoutError("already_paid", "Order is already paid")
        doubtful_key = self._in_doubt.get(order_id)
        if doubtful_key is not None and doubtful_key != idempotency_key:
            raise CheckoutError("payment_in_doubt",
                                "Previous attempt timed out; retry with the same idempotency key")
        try:
            charge = self.gateway.charge(order.amount, order.currency, payment_method, idempotency_key)
        except GatewayTimeout as e:
            self._in_doubt[order_id] = idempotency_key
            raise CheckoutError("payment_unknown", "Gateway timed out; outcome unknown") from e
        except IdempotencyError as e:
            raise CheckoutError("idempotency_key_reused", str(e)) from e
        except PaymentDeclined as e:
            order.attempts.append(e.code)
            raise CheckoutError(e.code, "Payment was declined") from e
        if charge.amount != order.amount:
            raise CheckoutError("amount_mismatch", "Gateway charged a different amount")
        order.charge_id = charge.id
        order.status = OrderStatus.PAID
        self._paid_keys[idempotency_key] = order_id
        self._in_doubt.pop(order_id, None)
        return order

    def refund(self, order_id: str, amount: int | None = None) -> Order:
        order = self.get(order_id)
        with self._lock_for(order_id):
            return self._refund_locked(order, amount)

    def _refund_locked(self, order: Order, amount: int | None) -> Order:
        if order.status in (OrderStatus.PENDING,):
            raise CheckoutError("not_paid", "Order has not been paid")
        amount = order.refundable if amount is None else amount
        if not isinstance(amount, int) or amount < 1:
            raise CheckoutError("invalid_amount", "Refund amount must be a positive integer")
        if amount > order.refundable:
            raise CheckoutError("over_refund", "Refund exceeds the remaining paid amount")
        self.gateway.refund(order.charge_id, amount)  # type: ignore[arg-type]
        order.refunded += amount
        order.status = OrderStatus.REFUNDED if order.refunded == order.amount else OrderStatus.PARTIALLY_REFUNDED
        return order
