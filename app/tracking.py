import asyncio
import json
import time
from collections import defaultdict

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app import geo
from app.db import Session
from app.errors import AppError, log
from app.models import Order, User
from app.redis_client import redis
from app.security import decode

router = APIRouter(prefix="/api/orders", tags=["tracking"])
listeners: dict[str, set[asyncio.Queue]] = defaultdict(set)
FINAL = {"DELIVERED", "CANCELLED"}


def eta_seconds(t: dict, rider: tuple | None) -> int | None:
    status = t["status"]
    if status in FINAL:
        return 0 if status == "DELIVERED" else None
    r_lat, r_lng, d_lat, d_lng = (float(t[k]) for k in ("r_lat", "r_lng", "d_lat", "d_lng"))
    if status == "PICKED_UP":
        lat, lng = rider or (r_lat, r_lng)
        return int(geo.seconds(lat, lng, d_lat, d_lng))
    prep = max(0.0, float(t["prep_until"]) - time.time()) if status != "READY" else 0.0
    to_restaurant = geo.seconds(*rider, r_lat, r_lng) if rider else 300.0
    return int(max(prep, to_restaurant) + geo.seconds(r_lat, r_lng, d_lat, d_lng))


async def rider_position(rider_id: str | None):
    if not rider_id:
        return None
    pos = (await redis.geopos("riders:geo", rider_id))[0]
    return (pos[1], pos[0]) if pos else None


async def publish(order_id: str, event: str, data: dict):
    await redis.publish(f"order:{order_id}", json.dumps({"event": event, "data": data}))


async def sync(order: Order, restaurant: User) -> dict:
    accepted = order.accepted_at or order.created_at
    info = {
        "status": order.status,
        "rider_id": order.rider_id or "",
        "r_lat": restaurant.lat,
        "r_lng": restaurant.lng,
        "d_lat": order.drop_lat,
        "d_lng": order.drop_lng,
        "prep_until": accepted.timestamp() + order.prep_minutes * 60,
    }
    async with redis.pipeline() as pipe:
        pipe.hset(f"track:{order.id}", mapping=info)
        pipe.expire(f"track:{order.id}", 86400)
        if order.rider_id:
            op = pipe.srem if order.status in FINAL else pipe.sadd
            op(f"rider_orders:{order.rider_id}", order.id)
        await pipe.execute()
    return info


async def status_changed(order: Order, restaurant: User):
    info = await sync(order, restaurant)
    eta = eta_seconds(info, await rider_position(order.rider_id))
    await publish(order.id, "status", {"order_id": order.id, "status": order.status, "rider_id": order.rider_id, "eta_seconds": eta})


async def rider_moved(rider_id: str, lat: float, lng: float):
    for order_id in await redis.smembers(f"rider_orders:{rider_id}"):
        info = await redis.hgetall(f"track:{order_id}")
        if not info:
            continue
        eta = eta_seconds(info, (lat, lng))
        await publish(order_id, "location", {"order_id": order_id, "rider_id": rider_id, "lat": lat, "lng": lng, "eta_seconds": eta})


async def fan_out():
    while True:
        try:
            async with redis.pubsub() as pubsub:
                await pubsub.psubscribe("order:*")
                while True:
                    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    if message:
                        order_id = message["channel"].split(":", 1)[1]
                        for queue in list(listeners.get(order_id, ())):
                            if not queue.full():
                                queue.put_nowait(json.loads(message["data"]))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("pubsub failed, reconnecting")
            await asyncio.sleep(1)


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/{order_id}/track")
async def track(order_id: str, request: Request, token: str | None = Query(None)):
    header = request.headers.get("authorization", "")
    raw = header[7:] if header.lower().startswith("bearer ") else token
    if not raw:
        raise AppError(401, "UNAUTHORIZED", "Bearer token required")
    actor = decode(raw)
    async with Session() as db:
        order = await db.get(Order, order_id)
        if not order or (actor.role != "admin" and actor.id not in (order.customer_id, order.restaurant_id, order.rider_id)):
            raise AppError(404, "NOT_FOUND", "Order not found")
        restaurant = await db.get(User, order.restaurant_id)

    async def stream():
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        listeners[order_id].add(queue)
        try:
            async with Session() as db:
                current = await db.get(Order, order_id)
            info = await sync(current, restaurant)
            position = await rider_position(current.rider_id)
            yield sse("snapshot", {
                "order_id": order_id,
                "status": current.status,
                "rider_id": current.rider_id,
                "location": {"lat": position[0], "lng": position[1]} if position else None,
                "eta_seconds": eta_seconds(info, position),
            })
            status = current.status
            while status not in FINAL:
                try:
                    message = await asyncio.wait_for(queue.get(), 10)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                status = message["data"].get("status", status)
                yield sse(message["event"], message["data"])
        finally:
            listeners[order_id].discard(queue)
            if not listeners[order_id]:
                listeners.pop(order_id, None)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
