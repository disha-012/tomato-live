import random

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.db import Session
from app.errors import AppError
from app.config import settings
from app.models import Rider, User
from app.orders import Point
from app.riders import store_location
from app.security import make_token

router = APIRouter(prefix="/api/eval", tags=["eval"])


class Actors(BaseModel):
    riders: int = Field(0, ge=0, le=500)
    restaurants: int = Field(0, ge=0, le=200)
    customers: int = Field(0, ge=0, le=1000)
    near: Point
    rider_capacity: int = Field(2, ge=1, le=5)


@router.post("/actors")
async def actors(body: Actors):
    if not settings.ENABLE_EVAL:
        raise AppError(404, "NOT_FOUND", "Not found")

    def make(role, spread):
        return User(role=role, lat=body.near.lat + random.uniform(-spread, spread), lng=body.near.lng + random.uniform(-spread, spread))

    riders = [make("rider", 0.008) for _ in range(body.riders)]
    restaurants = [make("restaurant", 0.004) for _ in range(body.restaurants)]
    customers = [make("customer", 0.02) for _ in range(body.customers)]
    async with Session.begin() as db:
        db.add_all(riders + restaurants + customers)
        await db.flush()
        db.add_all(Rider(id=r.id, capacity=body.rider_capacity) for r in riders)
    for r in riders:
        await store_location(r.id, r.lat, r.lng)

    def out(users):
        return [{"id": u.id, "token": make_token(u.id, u.role)} for u in users]

    return {
        "riders": [dict(x, capacity=body.rider_capacity) for x in out(riders)],
        "restaurants": out(restaurants),
        "customers": out(customers),
    }
