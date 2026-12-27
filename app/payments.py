import hashlib
import hmac
import json
import time

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import tracking
from app.config import settings
from app.db import Session
from app.errors import AppError
from app.models import Order, PaymentEvent, User

router = APIRouter(prefix="/api/payments", tags=["payments"])


class Data(BaseModel):
    order_id: str
    amount: float


class Event(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    type: str
    data: Data


def verify(raw: bytes, header: str):
    try:
        parts = dict(p.strip().split("=", 1) for p in header.split(","))
        stamp, given = int(parts["t"]), parts["v1"]
    except (ValueError, KeyError):
        raise AppError(400, "INVALID_SIGNATURE", "Malformed X-Signature header")
    expected = hmac.new(settings.PAYMENT_WEBHOOK_SECRET.encode(), f"{parts['t']}.".encode() + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), given.encode()):
        raise AppError(401, "INVALID_SIGNATURE", "Signature does not match")
    if abs(time.time() - stamp) > 300:
        raise AppError(401, "STALE_SIGNATURE", "Timestamp outside the allowed window")


@router.post("/webhook")
async def webhook(request: Request, x_signature: str = Header("")):
    raw = await request.body()
    verify(raw, x_signature)
    try:
        event = Event.model_validate(json.loads(raw))
    except (ValueError, ValidationError):
        raise AppError(422, "VALIDATION_ERROR", "Invalid event body")
    if event.type != "payment.succeeded":
        return {"status": "ignored"}
    async with Session.begin() as db:
        order = await db.scalar(select(Order).where(Order.id == event.data.order_id).with_for_update())
        if not order:
            raise AppError(404, "NOT_FOUND", "Order not found")
        if abs(order.total - event.data.amount) > 0.001:
            raise AppError(422, "AMOUNT_MISMATCH", "Amount does not match the order total")
        fresh = await db.execute(
            insert(PaymentEvent).values(id=event.id, order_id=order.id).on_conflict_do_nothing()
        )
        if fresh.rowcount != 1:
            return {"status": "duplicate"}
        order.paid = True
        restaurant = await db.get(User, order.restaurant_id)
    await tracking.status_changed(order, restaurant)
    return {"status": "processed"}
