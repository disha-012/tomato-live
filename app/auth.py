import asyncio
import hmac
from typing import Literal

import bcrypt
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.db import Session
from app.errors import AppError
from app.models import Rider, User
from app.redis_client import rate_limit
from app.security import make_token

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Register(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)
    password: str = Field(min_length=8, max_length=72)
    role: Literal["customer", "restaurant", "rider", "admin"]
    lat: float | None = Field(None, ge=-85, le=85)
    lng: float | None = Field(None, ge=-180, le=180)
    capacity: int = Field(2, ge=1, le=5)
    admin_secret: str = ""


class Login(BaseModel):
    email: str
    password: str = Field(max_length=72)


def result(user: User):
    return {"id": user.id, "role": user.role, "token": make_token(user.id, user.role)}


@router.post("/register", status_code=201)
async def register(body: Register, request: Request):
    await rate_limit(f"auth:{request.client.host}", 60, 60)
    if body.role == "admin" and not (
        settings.ADMIN_SECRET and hmac.compare_digest(body.admin_secret.encode(), settings.ADMIN_SECRET.encode())
    ):
        raise AppError(403, "FORBIDDEN", "Valid admin_secret required")
    if body.role == "restaurant" and (body.lat is None or body.lng is None):
        raise AppError(422, "VALIDATION_ERROR", "Restaurants need lat and lng")
    hashed = await asyncio.to_thread(bcrypt.hashpw, body.password.encode()[:72], bcrypt.gensalt())
    user = User(email=body.email.lower(), password=hashed.decode(), role=body.role, lat=body.lat, lng=body.lng)
    try:
        async with Session.begin() as db:
            db.add(user)
            await db.flush()
            if body.role == "rider":
                db.add(Rider(id=user.id, capacity=body.capacity))
    except IntegrityError:
        raise AppError(409, "EMAIL_TAKEN", "Email already registered")
    return result(user)


@router.post("/login")
async def login(body: Login, request: Request):
    await rate_limit(f"auth:{request.client.host}", 60, 60)
    async with Session() as db:
        user = await db.scalar(select(User).where(User.email == body.email.lower()))
    ok = user and await asyncio.to_thread(bcrypt.checkpw, body.password.encode()[:72], user.password.encode())
    if not ok:
        raise AppError(401, "UNAUTHORIZED", "Wrong email or password")
    return result(user)
