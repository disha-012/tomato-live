import time

from fastapi import APIRouter, Depends
from pydantic import AliasChoices, BaseModel, Field
from sqlalchemy import func, select, update

from app import tracking
from app.config import settings
from app.db import Session
from app.errors import AppError
from app.models import Offer, Order, Rider, User, now
from app.orders import view
from app.redis_client import rate_limit, redis
from app.security import Actor, require

router = APIRouter(prefix="/api/riders", tags=["riders"])


class Ping(BaseModel):
    lat: float = Field(ge=-85, le=85, validation_alias=AliasChoices("lat", "latitude"))
    lng: float = Field(ge=-180, le=180, validation_alias=AliasChoices("lng", "lon", "longitude"))


def own(rider_id: str, actor: Actor):
    if actor.role != "admin" and actor.id != rider_id:
        raise AppError(403, "FORBIDDEN", "Not your rider account")


async def store_location(rider_id: str, lat: float, lng: float):
    async with redis.pipeline() as pipe:
        pipe.geoadd("riders:geo", (lng, lat, rider_id))
        pipe.zadd("riders:seen", {rider_id: time.time()})
        await pipe.execute()


@router.post("/{rider_id}/location")
async def location(rider_id: str, body: Ping, actor: Actor = Depends(require("rider"))):
    own(rider_id, actor)
    await rate_limit(f"ping:{rider_id}", settings.PING_RATE_LIMIT, 5)
    await store_location(rider_id, body.lat, body.lng)
    await tracking.rider_moved(rider_id, body.lat, body.lng)
    return {"ok": True}


@router.get("/{rider_id}/offers")
async def offers(rider_id: str, actor: Actor = Depends(require("rider", "admin"))):
    own(rider_id, actor)
    async with Session() as db:
        rows = await db.scalars(
            select(Offer).where(Offer.rider_id == rider_id, Offer.status == "PENDING", Offer.expires_at > func.now())
        )
        return {"offers": [{"offer_id": o.id, "order_id": o.order_id, "expires_at": o.expires_at} for o in rows]}


@router.post("/{rider_id}/offers/{offer_id}/accept")
async def accept(rider_id: str, offer_id: str, actor: Actor = Depends(require("rider"))):
    own(rider_id, actor)
    failure = None
    async with Session.begin() as db:
        order_id = await db.scalar(select(Offer.order_id).where(Offer.id == offer_id, Offer.rider_id == rider_id))
        if not order_id:
            raise AppError(404, "NOT_FOUND", "Offer not found")
        order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update())
        offer = await db.scalar(select(Offer).where(Offer.id == offer_id).with_for_update())
        if offer.status == "ACCEPTED" and order.rider_id == rider_id:
            return view(order)
        expired = offer.status == "EXPIRED" or (
            offer.status == "PENDING" and await db.scalar(select(Offer.expires_at <= func.clock_timestamp()).where(Offer.id == offer_id))
        )
        if expired:
            offer.status = "EXPIRED"
            failure = AppError(409, "OFFER_EXPIRED", "The offer timed out")
        elif offer.status != "PENDING" or order.status != "READY" or order.rider_id:
            failure = AppError(409, "OFFER_UNAVAILABLE", "The order is no longer available")
        else:
            taken = await db.execute(
                update(Rider).where(Rider.id == rider_id, Rider.active_count < Rider.capacity)
                .values(active_count=Rider.active_count + 1)
            )
            if taken.rowcount != 1:
                raise AppError(409, "CAPACITY_EXCEEDED", "You are at capacity")
            offer.status = "ACCEPTED"
            order.rider_id = rider_id
            order.assigned_at = now()
            restaurant = await db.get(User, order.restaurant_id)
    if failure:
        raise failure
    await tracking.status_changed(order, restaurant)
    return view(order)
