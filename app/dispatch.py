import asyncio
import time
from datetime import timedelta

from sqlalchemy import exists, func, select, update
from sqlalchemy.exc import IntegrityError

from app import geo
from app.config import settings
from app.db import Session
from app.errors import log
from app.models import Offer, Order, Rider, User
from app.redis_client import redis

QUEUE = "queue:dispatch"


async def enqueue(order_id: str):
    await redis.lpush(QUEUE, order_id)


async def online_riders(lat: float, lng: float, radius_km: float) -> list[str]:
    found = await redis.geosearch("riders:geo", longitude=lng, latitude=lat, radius=radius_km, unit="km", sort="ASC", count=300)
    if not found:
        return []
    seen = await redis.zmscore("riders:seen", found)
    cutoff = time.time() - settings.RIDER_OFFLINE_SECONDS
    return [rider for rider, at in zip(found, seen) if at and at >= cutoff]


async def surge_factor() -> int:
    return 2 if await redis.get("surge") else 1


async def batch_candidates(db, order: Order, online: list[str]) -> list[str]:
    rows = await db.execute(
        select(Order.rider_id, Order.drop_lat, Order.drop_lng).where(
            Order.restaurant_id == order.restaurant_id,
            Order.status == "READY",
            Order.rider_id.in_(online),
        )
    )
    return [r for r, lat, lng in rows if geo.metres(lat, lng, order.drop_lat, order.drop_lng) <= 2000]


async def dispatch(order_id: str) -> bool:
    try:
        async with Session.begin() as db:
            order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update(skip_locked=True))
            if not order or order.status != "READY" or order.rider_id:
                return False
            if await db.scalar(select(exists().where(Offer.order_id == order_id, Offer.status == "PENDING"))):
                return False
            restaurant = await db.get(User, order.restaurant_id)
            online = await online_riders(restaurant.lat, restaurant.lng, settings.DISPATCH_RADIUS_KM * await surge_factor())
            if not online:
                return False
            pending = (
                select(func.count()).select_from(Offer)
                .where(Offer.rider_id == Rider.id, Offer.status == "PENDING").scalar_subquery()
            )
            free = set(await db.scalars(select(Rider.id).where(Rider.id.in_(online), Rider.active_count + pending < Rider.capacity)))
            tried = set(await db.scalars(
                select(Offer.rider_id).where(Offer.order_id == order_id, Offer.expires_at > func.now() - timedelta(seconds=120))
            ))
            batched = await batch_candidates(db, order, online)
            candidates = [r for r in dict.fromkeys(batched + online) if r in free and r not in tried]
            for rider_id in candidates:
                rider = await db.scalar(select(Rider).where(Rider.id == rider_id).with_for_update(skip_locked=True))
                if not rider:
                    continue
                held = await db.scalar(select(func.count()).select_from(Offer).where(Offer.rider_id == rider_id, Offer.status == "PENDING"))
                if rider.active_count + held >= rider.capacity:
                    continue
                db.add(Offer(order_id=order_id, rider_id=rider_id, expires_at=func.now() + timedelta(seconds=settings.OFFER_TTL_SECONDS)))
                return True
    except IntegrityError:
        return False
    return False


async def sweep():
    cutoff = time.time() - settings.RIDER_OFFLINE_SECONDS
    stale = await redis.zrangebyscore("riders:seen", 0, cutoff)
    if stale:
        await redis.zrem("riders:geo", *stale)
        await redis.zrem("riders:seen", *stale)
    if not await redis.zcard("riders:seen"):
        return
    async with Session.begin() as db:
        await db.execute(
            update(Offer).where(Offer.status == "PENDING", Offer.expires_at <= func.now()).values(status="EXPIRED")
        )
    async with Session() as db:
        waiting = (await db.scalars(
            select(Order.id).where(
                Order.status == "READY",
                Order.rider_id.is_(None),
                ~exists().where(Offer.order_id == Order.id, Offer.status == "PENDING"),
            ).order_by(Order.ready_at).limit(100)
        )).all()
    if len(waiting) > 0.5 * await redis.zcard("riders:seen"):
        await redis.set("surge", 1, ex=30)
    for order_id in waiting:
        await dispatch(order_id)


async def consume():
    while True:
        try:
            item = await redis.brpop(QUEUE, timeout=2)
            if item:
                await dispatch(item[1])
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("dispatch failed")
            await asyncio.sleep(1)


async def sweeper():
    while True:
        try:
            await sweep()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("sweep failed")
        await asyncio.sleep(1)


def start() -> list[asyncio.Task]:
    return [asyncio.create_task(consume()) for _ in range(4)] + [asyncio.create_task(sweeper())]
