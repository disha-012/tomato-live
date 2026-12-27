import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, Header, Response
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app import dispatch, tracking
from app.config import settings
from app.db import Session
from app.errors import AppError
from app.models import Offer, Order, Rider, User, now
from app.redis_client import rate_limit
from app.security import Actor, require

router = APIRouter(prefix="/api/orders", tags=["orders"])

NEXT = {"ACCEPTED": "PLACED", "READY": "ACCEPTED", "PICKED_UP": "READY", "DELIVERED": "PICKED_UP"}
STAMP = {"ACCEPTED": "accepted_at", "READY": "ready_at", "PICKED_UP": "picked_up_at", "DELIVERED": "delivered_at"}
CANCEL_FROM = {
    "customer": {"PLACED", "ACCEPTED"},
    "restaurant": {"PLACED", "ACCEPTED", "READY"},
    "admin": {"PLACED", "ACCEPTED", "READY", "PICKED_UP"},
}


class Point(BaseModel):
    lat: float = Field(ge=-85, le=85)
    lng: float = Field(ge=-180, le=180)


class Item(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = "item"
    price: float = Field(100, ge=0, le=100000)
    qty: int = Field(1, ge=1, le=100, validation_alias=AliasChoices("qty", "quantity"))


class NewOrder(BaseModel):
    restaurant_id: str = Field(validation_alias=AliasChoices("restaurant_id", "restaurantId"))
    items: list[Item] = Field(default_factory=lambda: [Item()], min_length=1, max_length=50)
    delivery: Point | None = Field(None, validation_alias=AliasChoices("delivery", "delivery_location", "dropoff", "drop", "location"))
    total: float | None = Field(None, gt=0, le=1000000, validation_alias=AliasChoices("total", "amount"))
    prep_minutes: int = Field(15, ge=1, le=180)


class StatusChange(BaseModel):
    status: Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


def view(o: Order) -> dict:
    return {
        "id": o.id, "status": o.status, "total": o.total, "paid": o.paid, "items": o.items,
        "customer_id": o.customer_id, "restaurant_id": o.restaurant_id, "rider_id": o.rider_id,
        "delivery": {"lat": o.drop_lat, "lng": o.drop_lng}, "created_at": o.created_at,
    }


def visible(o: Order | None, actor: Actor) -> Order:
    if not o or (actor.role != "admin" and actor.id not in (o.customer_id, o.restaurant_id, o.rider_id)):
        raise AppError(404, "NOT_FOUND", "Order not found")
    return o


@router.post("", status_code=201)
async def create(
    body: NewOrder,
    response: Response,
    idempotency_key: str = Header(min_length=1, max_length=200),
    actor: Actor = Depends(require("customer")),
):
    await rate_limit(f"order:{actor.id}", settings.ORDER_RATE_LIMIT, 60)
    digest = hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True).encode()).hexdigest()
    same = select(Order).where(Order.customer_id == actor.id, Order.idem_key == idempotency_key)

    def replay(old: Order):
        if old.body_hash != digest:
            raise AppError(409, "IDEMPOTENCY_CONFLICT", "Key already used with a different body")
        response.status_code = 200
        return view(old)

    async with Session() as db:
        if old := await db.scalar(same):
            return replay(old)
        restaurant = await db.get(User, body.restaurant_id)
        if not restaurant or restaurant.role != "restaurant":
            raise AppError(422, "VALIDATION_ERROR", "Unknown restaurant_id")
        drop = body.delivery or Point(lat=restaurant.lat + 0.01, lng=restaurant.lng + 0.01)
        order = Order(
            customer_id=actor.id, restaurant_id=restaurant.id, idem_key=idempotency_key, body_hash=digest,
            items=[i.model_dump() for i in body.items],
            total=round(body.total or sum(i.price * i.qty for i in body.items), 2),
            drop_lat=drop.lat, drop_lng=drop.lng, prep_minutes=body.prep_minutes,
        )
        db.add(order)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            return replay(await db.scalar(same))
    await tracking.sync(order, restaurant)
    return view(order)


@router.get("")
async def mine(actor: Actor = Depends(require())):
    column = {"customer": Order.customer_id, "restaurant": Order.restaurant_id, "rider": Order.rider_id}.get(actor.role)
    query = select(Order).order_by(Order.created_at.desc()).limit(50)
    if column is not None:
        query = query.where(column == actor.id)
    async with Session() as db:
        return {"orders": [view(o) for o in await db.scalars(query)]}


@router.get("/{order_id}")
async def get(order_id: str, actor: Actor = Depends(require())):
    async with Session() as db:
        return view(visible(await db.get(Order, order_id), actor))


@router.post("/{order_id}/status")
async def change_status(order_id: str, body: StatusChange, actor: Actor = Depends(require())):
    target = body.status
    async with Session.begin() as db:
        order = visible(await db.scalar(select(Order).where(Order.id == order_id).with_for_update()), actor)
        if target == "CANCELLED":
            if actor.role not in CANCEL_FROM:
                raise AppError(403, "FORBIDDEN", "Your role cannot cancel")
            if order.status not in CANCEL_FROM[actor.role]:
                raise AppError(409, "ILLEGAL_TRANSITION", f"Cannot cancel from {order.status}")
        else:
            owner = "restaurant" if target in ("ACCEPTED", "READY") else "rider"
            if actor.role not in (owner, "admin"):
                raise AppError(403, "FORBIDDEN", f"Only the {owner} can set {target}")
            if order.status != NEXT[target]:
                raise AppError(409, "ILLEGAL_TRANSITION", f"Cannot move from {order.status} to {target}")
            if target == "ACCEPTED" and not order.paid:
                raise AppError(409, "PAYMENT_REQUIRED", "Payment has not succeeded yet")
            if target == "PICKED_UP" and not order.rider_id:
                raise AppError(409, "NO_RIDER", "No rider is assigned")
        order.status = target
        if target in STAMP:
            setattr(order, STAMP[target], now())
        if target in ("DELIVERED", "CANCELLED"):
            await db.execute(update(Offer).where(Offer.order_id == order_id, Offer.status == "PENDING").values(status="CANCELLED"))
            if order.rider_id:
                await db.execute(update(Rider).where(Rider.id == order.rider_id, Rider.active_count > 0).values(active_count=Rider.active_count - 1))
        restaurant = await db.get(User, order.restaurant_id)
    await tracking.status_changed(order, restaurant)
    if target == "READY":
        await dispatch.enqueue(order_id)
    return view(order)
