"""Crypto / stablecoin checkout rules (USDT, USDC, SOL, XRP).

Simulated: nothing here connects to a real blockchain. The rules model the
facts a real integration has to get right, so they can be tested:

* each asset has a fixed number of decimals (base units)
    - USDC / USDT: 6 decimals   - SOL: 9 decimals (lamports)   - XRP: 6 decimals (drops)
* a payment counts only after enough confirmations / finality on its network
* the price is quoted for a limited time (exchange rates move)
* the same transaction must never pay two orders (replay)
* XRP Ledger payments to a shared address are matched by a destination tag
* paying the right token on the wrong network is a different asset

Confirmation thresholds are this repository's policy, set per network.
"""
from __future__ import annotations

import itertools
import secrets
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal

from .service import CheckoutError, CheckoutService, OrderStatus

DECIMALS = {
    ("USDC", "ethereum"): 6,
    ("USDC", "solana"): 6,
    ("USDT", "ethereum"): 6,
    ("USDT", "tron"): 6,
    ("USDT", "solana"): 6,
    ("SOL", "solana"): 9,
    ("XRP", "xrpl"): 6,
}

# Only these token contracts count as the real asset. Anyone can deploy a token
# named "USDT"; the contract / mint address is the identity (issuer-published).
TOKEN_CONTRACTS = {
    ("USDC", "ethereum"): "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
    ("USDC", "solana"): "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    ("USDT", "ethereum"): "0xdAC17F958D2ee523a2206206994597C13D831ec7",
    ("USDT", "tron"): "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
    ("USDT", "solana"): "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
}
STABLECOINS = {"USDC", "USDT"}
MAX_PEG_DEVIATION = Decimal("0.02")  # refuse to quote a stablecoin trading >2% off $1

# Policy: confirmations required before an order is marked paid, chosen to wait
# for each network's own notion of finality:
#   ethereum: ~2 epochs (64 slots) until a block is finalized
#   tron:     19 confirmations (a block is solidified once 19 of 27 SRs confirm)
#   solana:   32 confirmed blocks, matching "finalized" commitment
#   xrpl:     1 validated ledger (XRP Ledger consensus is final once validated)
REQUIRED_CONFIRMATIONS = {"ethereum": 64, "tron": 19, "solana": 32, "xrpl": 1}

QUOTE_TTL_SECONDS = 15 * 60


def to_base_units(amount: str | Decimal, asset: str, network: str) -> int:
    """'12.5' USDC -> 12_500_000. Rejects more decimals than the asset has."""
    d = Decimal(str(amount))
    places = DECIMALS[(asset, network)]
    scaled = d * (Decimal(10) ** places)
    if scaled != scaled.to_integral_value():
        raise CheckoutError("too_many_decimals", f"{asset} has only {places} decimals")
    if scaled <= 0:
        raise CheckoutError("invalid_amount", "Amount must be positive")
    return int(scaled)


@dataclass(frozen=True)
class Quote:
    id: str
    order_id: str
    asset: str
    network: str
    amount_base: int  # amount to pay, in base units
    destination: str
    destination_tag: int | None
    expires_at: float


@dataclass(frozen=True)
class OnChainTx:
    tx_hash: str
    asset: str
    network: str
    amount_base: int
    destination: str
    confirmations: int
    destination_tag: int | None = None
    block_time: float = 0.0  # when the transaction was included on chain
    token_contract: str | None = None  # None for native SOL / XRP
    sender: str = "customer-wallet"
    # XRP Ledger: with the partial-payment flag, Amount is only a MAXIMUM; the
    # ledger's delivered_amount metadata is what actually arrived.
    partial_payment: bool = False
    delivered_amount: int | None = None


class CryptoCheckout:
    def __init__(self, service: CheckoutService, clock=None) -> None:
        import time

        self.service = service
        self.clock = clock or time.time
        self._ids = itertools.count(1)
        self.quotes: dict[str, Quote] = {}
        self._used_tx: dict[str, str] = {}  # tx hash -> order id
        self.overpaid: dict[str, int] = {}  # order id -> base units owed back to the customer
        self._senders: dict[str, str] = {}  # order id -> address that actually paid
        self._tags: set[int] = set()

    def _new_tag(self) -> int:
        # Random, unique 32-bit tag: sequential tags are guessable and collide across systems.
        while True:
            tag = secrets.randbelow(2**32 - 1) + 1
            if tag not in self._tags:
                self._tags.add(tag)
                return tag

    def quote(self, order_id: str, asset: str, network: str, jpy_per_unit: str, destination: str,
              usd_jpy: str | None = None) -> Quote:
        order = self.service.get(order_id)
        if order.status != OrderStatus.PENDING:
            raise CheckoutError("already_paid", "Order is already paid")
        if (asset, network) not in DECIMALS:
            raise CheckoutError("unsupported_asset", f"{asset} on {network} is not supported")
        rate = Decimal(jpy_per_unit)
        if rate <= 0:
            raise CheckoutError("invalid_rate", "Rate must be positive")
        if asset in STABLECOINS:
            # A stablecoin is not guaranteed to be worth $1 (USDC fell to ~$0.88 in March 2023).
            if usd_jpy is None:
                raise CheckoutError("missing_reference_rate", "USD/JPY reference needed for a stablecoin")
            implied_usd = rate / Decimal(usd_jpy)
            if abs(implied_usd - 1) > MAX_PEG_DEVIATION:
                raise CheckoutError("stablecoin_off_peg", f"{asset} is trading at ${implied_usd:.3f}")
        places = DECIMALS[(asset, network)]
        # Round UP so the merchant never receives less than the yen price.
        units = (Decimal(order.amount) / rate).quantize(Decimal(1).scaleb(-places), rounding=ROUND_UP)
        tag = self._new_tag() if network == "xrpl" else None
        q = Quote(id=f"q_{next(self._ids)}", order_id=order_id, asset=asset, network=network,
                  amount_base=to_base_units(units, asset, network), destination=destination,
                  destination_tag=tag, expires_at=self.clock() + QUOTE_TTL_SECONDS)
        self.quotes[q.id] = q
        return q

    def settle(self, quote_id: str, tx: OnChainTx) -> str:
        """Apply an observed transaction to a quote. Returns the resulting order status."""
        q = self.quotes.get(quote_id)
        if q is None:
            raise CheckoutError("not_found", "Quote not found")
        order = self.service.get(q.order_id)

        if self._used_tx.get(tx.tx_hash) not in (None, q.order_id):
            raise CheckoutError("duplicate_tx", "This transaction already paid another order")
        if order.status != OrderStatus.PENDING:
            if self._used_tx.get(tx.tx_hash) == q.order_id:
                return order.status.value  # same tx reported again: idempotent
            raise CheckoutError("already_paid", "Order is already paid")
        if (tx.asset, tx.network) != (q.asset, q.network):
            raise CheckoutError("wrong_asset_or_network", "Paid with a different token or network")
        expected_contract = TOKEN_CONTRACTS.get((q.asset, q.network))
        if expected_contract is None:
            if tx.token_contract is not None:
                raise CheckoutError("unknown_token_contract", "Native asset expected, got a token")
        else:
            got = tx.token_contract or ""
            same = (got.lower() == expected_contract.lower()) if q.network == "ethereum" else (got == expected_contract)
            if not same:
                raise CheckoutError("unknown_token_contract", "Look-alike token: contract does not match the issuer's")
        if tx.destination != q.destination:
            raise CheckoutError("wrong_destination", "Sent to a different address")
        if q.network == "xrpl" and tx.destination_tag != q.destination_tag:
            raise CheckoutError("wrong_destination_tag", "XRP payment has a missing or wrong destination tag")
        # Judge expiry by when the customer's transaction hit the chain, not by when
        # we happened to notice it - a slow indexer must not reject an on-time payment.
        if tx.block_time > q.expires_at:
            raise CheckoutError("quote_expired", "Paid after the quote expired")
        received = tx.amount_base
        if q.network == "xrpl":
            if tx.delivered_amount is None:
                raise CheckoutError("delivered_amount_missing", "XRP payment without delivered_amount")
            received = tx.delivered_amount  # never trust Amount: partial payments
        if received < q.amount_base:
            raise CheckoutError("underpaid", "Received less than the quoted amount")
        if tx.confirmations < REQUIRED_CONFIRMATIONS[q.network]:
            return "awaiting_confirmations"

        if received > q.amount_base:
            self.overpaid[order.id] = received - q.amount_base
        self._senders[order.id] = tx.sender
        self._used_tx[tx.tx_hash] = order.id
        order.status = OrderStatus.PAID
        order.charge_id = tx.tx_hash
        return order.status.value

    def revert(self, tx_hash: str) -> str:
        """The chain reorganised and dropped this transaction: undo the payment."""
        order_id = self._used_tx.pop(tx_hash, None)
        if order_id is None:
            raise CheckoutError("unknown_tx", "Transaction was not applied")
        order = self.service.get(order_id)
        order.status = OrderStatus.PENDING
        order.charge_id = None
        self.overpaid.pop(order_id, None)
        return order.status.value

    def return_overpayment(self, order_id: str, to_address: str) -> int:
        """Send an overpayment back - only to the exact address that paid.

        Address-poisoning attacks plant look-alike addresses (same first/last
        characters) in transaction history; a refund copied from history goes to
        the attacker. So the destination must equal the recorded payer, in full.
        """
        owed = self.overpaid.get(order_id)
        if not owed:
            raise CheckoutError("nothing_owed", "No overpayment to return")
        if to_address != self._senders.get(order_id):
            raise CheckoutError("refund_address_mismatch", "Refund address is not the address that paid")
        del self.overpaid[order_id]
        return owed
