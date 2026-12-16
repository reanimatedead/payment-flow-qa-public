"""Minimal checkout web app (FastAPI) used as the system under test."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Header
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from .gateway import FakeGateway, StripeGateway
from .service import CheckoutError, CheckoutService


def build_gateway():
    if os.getenv("GATEWAY") == "stripe":
        return StripeGateway(api_base=os.getenv("STRIPE_API_BASE"))
    return FakeGateway()


app = FastAPI(title="payment-flow-qa")
service = CheckoutService(build_gateway())
STATUS = {"not_found": 404}


@app.exception_handler(CheckoutError)
async def _checkout_error(_, exc: CheckoutError):
    return JSONResponse(status_code=STATUS.get(exc.code, 400), content={"error": exc.code, "message": str(exc)})


class OrderIn(BaseModel):
    amount: int
    currency: str = "jpy"


class PayIn(BaseModel):
    payment_method: str


class RefundIn(BaseModel):
    amount: int | None = None


def _out(o):
    return {"id": o.id, "amount": o.amount, "currency": o.currency, "status": o.status.value,
            "refunded": o.refunded, "attempts": o.attempts}


@app.post("/api/orders", status_code=201)
def create_order(body: OrderIn):
    return _out(service.create_order(body.amount, body.currency))


@app.get("/api/orders/{order_id}")
def get_order(order_id: str):
    return _out(service.get(order_id))


@app.post("/api/orders/{order_id}/pay")
def pay(order_id: str, body: PayIn, idempotency_key: str = Header(default="")):
    return _out(service.pay(order_id, body.payment_method, idempotency_key))


@app.post("/api/orders/{order_id}/refund")
def refund(order_id: str, body: RefundIn):
    return _out(service.refund(order_id, body.amount))


@app.get("/", response_class=HTMLResponse)
def checkout_page():
    return (Path(__file__).parent / "checkout.html").read_text(encoding="utf-8")
