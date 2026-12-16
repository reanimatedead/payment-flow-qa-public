"""Tests derived from real, documented payment incidents (TC-63 - TC-74).

Each test names the incident it guards against; README.md links the sources.
Everything is simulated - no chain or card network is contacted.
"""
import pytest

from app.crypto import REQUIRED_CONFIRMATIONS, TOKEN_CONTRACTS, CryptoCheckout, OnChainTx
from app.gateway import FakeGateway
from app.service import CheckoutError, CheckoutService, OrderStatus

ADDR = "merchant-address"


def setup(amount=3000):
    svc = CheckoutService(gw := FakeGateway())
    return svc, gw, CryptoCheckout(svc), svc.create_order(amount)


def tx(q, **over):
    base = dict(tx_hash="0xabc", asset=q.asset, network=q.network, amount_base=q.amount_base,
                destination=q.destination, destination_tag=q.destination_tag,
                confirmations=REQUIRED_CONFIRMATIONS[q.network], block_time=q.expires_at - 60,
                token_contract=TOKEN_CONTRACTS.get((q.asset, q.network)))
    base.update(over)
    return OnChainTx(**base)


# --- XRP partial payments exploit (Bitfinex attempt, Jan 2024; BitoPro loss) --------------
def test_tc63_xrp_partial_payment_with_huge_amount_but_tiny_delivery_is_underpaid():
    svc, gw, cc, o = setup()
    q = cc.quote(o.id, "XRP", "xrpl", "300", ADDR)
    attack = tx(q, amount_base=25_000_000_000 * 10**6, partial_payment=True, delivered_amount=1_000)
    with pytest.raises(CheckoutError) as e:
        cc.settle(q.id, attack)
    assert e.value.code == "underpaid"
    assert o.status is OrderStatus.PENDING


def test_tc64_xrp_payment_without_delivered_amount_is_not_trusted():
    svc, gw, cc, o = setup()
    q = cc.quote(o.id, "XRP", "xrpl", "300", ADDR)
    with pytest.raises(CheckoutError) as e:
        cc.settle(q.id, tx(q, delivered_amount=None))
    assert e.value.code == "delivered_amount_missing"


def test_tc65_xrp_partial_payment_that_delivers_in_full_is_accepted():
    svc, gw, cc, o = setup()
    q = cc.quote(o.id, "XRP", "xrpl", "300", ADDR)
    assert cc.settle(q.id, tx(q, partial_payment=True, delivered_amount=q.amount_base)) == "paid"


# --- Counterfeit tokens: same name/symbol "USDT", different contract ------------------------
@pytest.mark.parametrize("asset,network", [("USDT", "tron"), ("USDT", "ethereum"), ("USDC", "solana")])
def test_tc66_lookalike_token_with_wrong_contract_is_rejected(asset, network):
    svc, gw, cc, o = setup()
    q = cc.quote(o.id, asset, network, "150", ADDR, usd_jpy="150")
    with pytest.raises(CheckoutError) as e:
        cc.settle(q.id, tx(q, token_contract="FakeUSDTcontract111111111111111"))
    assert e.value.code == "unknown_token_contract"


def test_tc67_evm_contract_address_case_does_not_matter_but_base58_does():
    svc, gw, cc, o = setup()
    q = cc.quote(o.id, "USDT", "ethereum", "150", ADDR, usd_jpy="150")
    assert cc.settle(q.id, tx(q, token_contract=TOKEN_CONTRACTS[("USDT", "ethereum")].lower())) == "paid"
    svc2, gw2, cc2, o2 = setup()
    q2 = cc2.quote(o2.id, "USDT", "solana", "150", ADDR, usd_jpy="150")
    with pytest.raises(CheckoutError):  # Solana mint addresses are case-sensitive
        cc2.settle(q2.id, tx(q2, token_contract=TOKEN_CONTRACTS[("USDT", "solana")].lower()))


def test_tc68_native_sol_payment_must_not_carry_a_token_contract():
    svc, gw, cc, o = setup()
    q = cc.quote(o.id, "SOL", "solana", "20000", ADDR)
    with pytest.raises(CheckoutError) as e:
        cc.settle(q.id, tx(q, token_contract="SomeTokenMint"))
    assert e.value.code == "unknown_token_contract"


# --- Stablecoin depeg (USDC fell to ~$0.88 after SVB failed, Mar 2023) -----------------------
@pytest.mark.parametrize("jpy_per_usdc,ok", [("150", True), ("147.5", True), ("132", False), ("120", False)])
def test_tc69_stablecoin_quote_refused_when_off_peg(jpy_per_usdc, ok):
    svc, gw, cc, o = setup()
    if ok:
        assert cc.quote(o.id, "USDC", "ethereum", jpy_per_usdc, ADDR, usd_jpy="150")
    else:  # 132/150 = $0.88, the March 2023 low
        with pytest.raises(CheckoutError) as e:
            cc.quote(o.id, "USDC", "ethereum", jpy_per_usdc, ADDR, usd_jpy="150")
        assert e.value.code == "stablecoin_off_peg"


def test_tc70_stablecoin_quote_without_reference_rate_is_refused():
    svc, gw, cc, o = setup()
    with pytest.raises(CheckoutError) as e:
        cc.quote(o.id, "USDT", "tron", "150", ADDR)
    assert e.value.code == "missing_reference_rate"


# --- Address poisoning (e.g. ~50M USDT lost, Dec 2025) ---------------------------------------
def test_tc71_overpayment_refund_to_lookalike_address_is_refused():
    svc, gw, cc, o = setup()
    q = cc.quote(o.id, "USDT", "tron", "150", ADDR, usd_jpy="150")
    real = "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE"
    lookalike = "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLXE"  # same start and end, differs inside
    cc.settle(q.id, tx(q, amount_base=q.amount_base + 500_000, sender=real))
    with pytest.raises(CheckoutError) as e:
        cc.return_overpayment(o.id, lookalike)
    assert e.value.code == "refund_address_mismatch"
    assert cc.return_overpayment(o.id, real) == 500_000


# --- Reorg (Ethereum beacon chain 7-block reorg, May 2022) -----------------------------------
def test_tc72_payment_seven_blocks_deep_is_not_yet_final_on_ethereum():
    svc, gw, cc, o = setup()
    q = cc.quote(o.id, "USDC", "ethereum", "150", ADDR, usd_jpy="150")
    assert cc.settle(q.id, tx(q, confirmations=7)) == "awaiting_confirmations"


# --- Network timeout after the charge was created (Stripe idempotency guidance) -------------
def test_tc73_timeout_then_retry_with_same_key_charges_once():
    svc, gw, cc, o = setup()
    gw.timeout_after_next_charge = True
    with pytest.raises(CheckoutError) as e:
        svc.pay(o.id, "pm_card_visa", "k1")
    assert e.value.code == "payment_unknown"
    assert o.status is OrderStatus.PENDING and len(gw.charges) == 1  # money moved, we don't know yet
    svc.pay(o.id, "pm_card_visa", "k1")
    assert o.status is OrderStatus.PAID and len(gw.charges) == 1


def test_tc74_after_timeout_a_new_key_is_refused_to_prevent_double_charge():
    svc, gw, cc, o = setup()
    gw.timeout_after_next_charge = True
    with pytest.raises(CheckoutError):
        svc.pay(o.id, "pm_card_mastercard", "k1")
    with pytest.raises(CheckoutError) as e:
        svc.pay(o.id, "pm_card_mastercard", "k2")
    assert e.value.code == "payment_in_doubt"
    assert len(gw.charges) == 1
