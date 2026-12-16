"""Stablecoin / crypto checkout rules: USDT, USDC, SOL, XRP (TC-32 - TC-46, TC-61 - TC-62). Simulated."""
import pytest

from app.crypto import (QUOTE_TTL_SECONDS, REQUIRED_CONFIRMATIONS, TOKEN_CONTRACTS, CryptoCheckout,
                        OnChainTx, to_base_units)
from app.gateway import FakeGateway
from app.service import CheckoutError, CheckoutService, OrderStatus

ASSETS = [
    ("USDC", "ethereum", "150"), ("USDC", "solana", "150"),
    ("USDT", "ethereum", "150"), ("USDT", "tron", "150"), ("USDT", "solana", "150"),
    ("SOL", "solana", "20000"), ("XRP", "xrpl", "300"),
]
ADDR = "merchant-address"


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env():
    svc = CheckoutService(FakeGateway())
    clock = Clock()
    return svc, CryptoCheckout(svc, clock), clock


USD_JPY = "150"


def quote(cc, order_id, asset, network, rate, dest):
    """All quotes in these tests use USD/JPY 150, so a 150 JPY stablecoin is exactly on peg."""
    return cc.quote(order_id, asset, network, rate, dest, usd_jpy=USD_JPY)


def tx_for(q, **over):
    base = dict(tx_hash="0xabc", asset=q.asset, network=q.network, amount_base=q.amount_base,
                destination=q.destination, destination_tag=q.destination_tag,
                confirmations=REQUIRED_CONFIRMATIONS[q.network], block_time=q.expires_at - 60,
                token_contract=TOKEN_CONTRACTS.get((q.asset, q.network)))
    base.update(over)
    if q.network == "xrpl" and "delivered_amount" not in over:
        base["delivered_amount"] = base["amount_base"]  # a normal (non-partial) payment
    return OnChainTx(**base)


# --- Units / precision -------------------------------------------------------------
@pytest.mark.parametrize("amount,asset,network,expected", [
    ("12.5", "USDC", "ethereum", 12_500_000),
    ("0.000001", "USDT", "tron", 1),
    ("1", "SOL", "solana", 1_000_000_000),
    ("0.000000001", "SOL", "solana", 1),
    ("2.5", "XRP", "xrpl", 2_500_000),
])
def test_tc32_decimal_to_base_units_per_asset(amount, asset, network, expected):
    assert to_base_units(amount, asset, network) == expected


@pytest.mark.parametrize("amount,asset,network", [
    ("0.0000001", "USDC", "solana"),   # 7 decimals, USDC has 6
    ("0.0000000001", "SOL", "solana"),  # 10 decimals, SOL has 9
    ("0.0000001", "XRP", "xrpl"),       # 7 decimals, XRP has 6
])
def test_tc33_more_decimals_than_the_asset_has_is_rejected(amount, asset, network):
    with pytest.raises(CheckoutError) as e:
        to_base_units(amount, asset, network)
    assert e.value.code == "too_many_decimals"


# --- Quote ---------------------------------------------------------------------------
def test_tc34_quote_rounds_up_so_merchant_is_never_short(env):
    svc, cc, _ = env
    o = svc.create_order(1000)
    q = quote(cc, o.id, "USDC", "solana", "149.99", ADDR)  # 1000/149.99 = 6.66711114...
    assert q.amount_base == 6_667_112


def test_tc35_unsupported_token_network_pair_rejected(env):
    svc, cc, _ = env
    o = svc.create_order(1000)
    with pytest.raises(CheckoutError) as e:
        quote(cc, o.id, "USDC", "tron", "150", ADDR)
    assert e.value.code == "unsupported_asset"


def test_tc36_xrp_destination_tags_are_unique_and_not_sequential(env):
    svc, cc, _ = env
    tags = [quote(cc, svc.create_order(1000).id, "XRP", "xrpl", "300", ADDR).destination_tag
            for _ in range(500)]
    assert len(set(tags)) == 500
    assert all(0 < t < 2**32 for t in tags)
    steps = {b - a for a, b in zip(tags, tags[1:])}
    assert len(steps) > 1  # not a fixed-step counter


# --- Settlement: same rules for every asset ------------------------------------------
@pytest.mark.parametrize("asset,network,rate", ASSETS)
def test_tc37_exact_payment_with_enough_confirmations_marks_paid(env, asset, network, rate):
    svc, cc, _ = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, asset, network, rate, ADDR)
    assert cc.settle(q.id, tx_for(q)) == "paid"
    assert o.status is OrderStatus.PAID


@pytest.mark.parametrize("asset,network,rate", ASSETS)
def test_tc38_not_enough_confirmations_stays_pending(env, asset, network, rate):
    svc, cc, _ = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, asset, network, rate, ADDR)
    need = REQUIRED_CONFIRMATIONS[network]
    if need > 1:
        assert cc.settle(q.id, tx_for(q, confirmations=need - 1)) == "awaiting_confirmations"
    assert cc.settle(q.id, tx_for(q, confirmations=0)) == "awaiting_confirmations"
    assert o.status is OrderStatus.PENDING


@pytest.mark.parametrize("asset,network,rate", ASSETS)
def test_tc39_underpayment_by_one_base_unit_is_rejected(env, asset, network, rate):
    svc, cc, _ = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, asset, network, rate, ADDR)
    with pytest.raises(CheckoutError) as e:
        cc.settle(q.id, tx_for(q, amount_base=q.amount_base - 1))
    assert e.value.code == "underpaid"


@pytest.mark.parametrize("asset,network,rate", ASSETS)
def test_tc40_overpayment_is_accepted_and_difference_recorded(env, asset, network, rate):
    svc, cc, _ = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, asset, network, rate, ADDR)
    assert cc.settle(q.id, tx_for(q, amount_base=q.amount_base + 5)) == "paid"
    assert cc.overpaid[o.id] == 5


def test_tc41_same_token_on_wrong_network_is_rejected(env):
    svc, cc, _ = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, "USDT", "tron", "150", ADDR)
    with pytest.raises(CheckoutError) as e:
        cc.settle(q.id, tx_for(q, network="ethereum"))
    assert e.value.code == "wrong_asset_or_network"


def test_tc42_xrp_missing_or_wrong_destination_tag_is_rejected(env):
    svc, cc, _ = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, "XRP", "xrpl", "300", ADDR)
    for tag in (None, q.destination_tag + 1):
        with pytest.raises(CheckoutError) as e:
            cc.settle(q.id, tx_for(q, destination_tag=tag))
        assert e.value.code == "wrong_destination_tag"


def test_tc43_payment_included_after_quote_expiry_is_rejected(env):
    svc, cc, clock = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, "USDC", "ethereum", "150", ADDR)
    with pytest.raises(CheckoutError) as e:
        cc.settle(q.id, tx_for(q, block_time=q.expires_at + 1))
    assert e.value.code == "quote_expired"


def test_tc61_on_time_payment_noticed_late_is_still_accepted(env):
    svc, cc, clock = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, "USDC", "ethereum", "150", ADDR)
    clock.t += QUOTE_TTL_SECONDS + 3600  # our watcher was an hour late
    assert cc.settle(q.id, tx_for(q, block_time=q.expires_at - 1)) == "paid"


def test_tc62_reorged_transaction_reverts_order_and_frees_tx(env):
    svc, cc, _ = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, "SOL", "solana", "20000", ADDR)
    cc.settle(q.id, tx_for(q, tx_hash="0xdropped"))
    assert cc.revert("0xdropped") == "pending"
    assert o.status is OrderStatus.PENDING and o.charge_id is None
    assert cc.settle(q.id, tx_for(q, tx_hash="0xreplacement")) == "paid"


def test_tc44_one_transaction_cannot_pay_two_orders(env):
    svc, cc, _ = env
    q1 = quote(cc, svc.create_order(3000).id, "USDC", "solana", "150", ADDR)
    q2 = quote(cc, svc.create_order(3000).id, "USDC", "solana", "150", ADDR)
    cc.settle(q1.id, tx_for(q1, tx_hash="0xsame"))
    with pytest.raises(CheckoutError) as e:
        cc.settle(q2.id, tx_for(q2, tx_hash="0xsame"))
    assert e.value.code == "duplicate_tx"


def test_tc45_same_transaction_reported_twice_is_idempotent(env):
    svc, cc, _ = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, "SOL", "solana", "20000", ADDR)
    assert cc.settle(q.id, tx_for(q)) == "paid"
    assert cc.settle(q.id, tx_for(q)) == "paid"


def test_tc46_wrong_destination_address_is_rejected(env):
    svc, cc, _ = env
    o = svc.create_order(3000)
    q = quote(cc, o.id, "USDC", "ethereum", "150", ADDR)
    with pytest.raises(CheckoutError) as e:
        cc.settle(q.id, tx_for(q, destination="attacker-address"))
    assert e.value.code == "wrong_destination"
