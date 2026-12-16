"""HTTP-level tests: status codes, error shape, idempotency header."""
import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.gateway import FakeGateway
from app.service import CheckoutService


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "service", CheckoutService(FakeGateway()))
    return TestClient(main.app)


def new_order(client, amount=3000):
    r = client.post("/api/orders", json={"amount": amount})
    assert r.status_code == 201
    return r.json()["id"]


def test_tc18_pay_returns_200_and_paid(client):
    oid = new_order(client)
    r = client.post(f"/api/orders/{oid}/pay", json={"payment_method": "pm_card_visa"},
                    headers={"Idempotency-Key": "k1"})
    assert r.status_code == 200 and r.json()["status"] == "paid"


def test_tc19_decline_returns_400_with_machine_readable_code(client):
    oid = new_order(client)
    r = client.post(f"/api/orders/{oid}/pay", json={"payment_method": "pm_card_chargeDeclined"},
                    headers={"Idempotency-Key": "k1"})
    assert r.status_code == 400
    assert r.json()["error"] == "card_declined"


def test_tc20_unknown_order_returns_404(client):
    r = client.get("/api/orders/ord_missing")
    assert r.status_code == 404 and r.json()["error"] == "not_found"


def test_tc21_invalid_amount_returns_400(client):
    r = client.post("/api/orders", json={"amount": 0})
    assert r.status_code == 400 and r.json()["error"] == "invalid_amount"
