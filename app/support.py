import json
import re

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app import tracking
from app.config import settings
from app.db import Session
from app.errors import AppError, log
from app.models import Offer, Order, User, now
from app.redis_client import rate_limit
from app.security import Actor, require

router = APIRouter(prefix="/api/support", tags=["support"])

REASONS = {
    "PAYMENT_PENDING": "payment has not been confirmed yet",
    "RESTAURANT_NOT_ACCEPTED": "the restaurant has not accepted the order yet",
    "KITCHEN_DELAY": "the kitchen is taking longer than the estimated preparation time",
    "NO_RIDER_AVAILABLE": "no rider is available nearby yet",
    "RIDERS_NOT_RESPONDING": "riders offered this order have not accepted it",
    "RIDER_PICKUP_DELAY": "the rider has not picked up the order yet",
    "RIDER_EN_ROUTE_DELAY": "the trip to you is taking longer than expected",
    "ON_TIME": "there is no delay on record",
    "CANCELLED": "the order was cancelled",
    "DELIVERED": "the order has been delivered",
}
STATUSES = ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    order_id: str | None = None


def minutes_since(moment) -> float:
    return (now() - moment).total_seconds() / 60


def classify(o: Order, expired_offers: int) -> str:
    if o.status in ("DELIVERED", "CANCELLED"):
        return o.status
    if o.status == "PLACED":
        if not o.paid:
            return "PAYMENT_PENDING"
        return "RESTAURANT_NOT_ACCEPTED" if minutes_since(o.created_at) > 3 else "ON_TIME"
    if o.status == "ACCEPTED":
        return "KITCHEN_DELAY" if minutes_since(o.accepted_at) > o.prep_minutes else "ON_TIME"
    if o.status == "READY":
        if not o.rider_id:
            if expired_offers:
                return "RIDERS_NOT_RESPONDING"
            return "NO_RIDER_AVAILABLE" if minutes_since(o.ready_at) > 0.5 else "ON_TIME"
        return "RIDER_PICKUP_DELAY" if minutes_since(o.assigned_at) > 10 else "ON_TIME"
    return "RIDER_EN_ROUTE_DELAY" if minutes_since(o.picked_up_at) > 20 else "ON_TIME"


async def expired_count(db, order_id: str) -> int:
    return await db.scalar(select(func.count()).select_from(Offer).where(Offer.order_id == order_id, Offer.status == "EXPIRED"))


async def get_order_facts(actor: Actor, order_id: str | None) -> dict:
    async with Session() as db:
        query = select(Order).where(Order.customer_id == actor.id)
        if order_id:
            query = query.where(Order.id == order_id)
        order = await db.scalar(query.order_by(Order.created_at.desc()).limit(1))
        if not order:
            raise AppError(404, "NOT_FOUND", "Order not found")
        restaurant = await db.get(User, order.restaurant_id)
        reason = classify(order, await expired_count(db, order.id))
    info = await tracking.sync(order, restaurant)
    eta = tracking.eta_seconds(info, await tracking.rider_position(order.rider_id))
    return {
        "order_id": order.id, "status": order.status, "paid": order.paid,
        "rider_assigned": bool(order.rider_id),
        "eta_minutes": None if eta is None else max(0, round(eta / 60)),
        "delay_reason": reason, "explanation": REASONS[reason],
    }


def template(facts: dict) -> str:
    text = f"Your order {facts['order_id'][:8]} is {facts['status'].replace('_', ' ').lower()}"
    text += ": " + facts["explanation"] + "."
    if facts["eta_minutes"] and facts["status"] != "DELIVERED":
        text += f" Estimated arrival in about {facts['eta_minutes']} minutes."
    return text


def grounded(answer: str, status: str) -> bool:
    upper = answer.upper().replace("PICKED UP", "PICKED_UP")
    claimed = {s for s in STATUSES if re.search(rf"\b{s}\b", upper)}
    return claimed <= {status}


async def llm_answer(question: str, facts: dict) -> str | None:
    tool = {"type": "function", "function": {"name": "get_order_status", "description": "Read the customer's order", "parameters": {"type": "object", "properties": {}}}}
    messages = [
        {"role": "system", "content": "You are Tomato support. Call get_order_status, then answer in two sentences using only its data. Never invent a status, time or reason."},
        {"role": "user", "content": question},
    ]
    async with httpx.AsyncClient(timeout=12, headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"}) as client:
        async def call(choice):
            body = {"model": settings.OPENAI_MODEL, "messages": messages, "tools": [tool], "tool_choice": choice}
            r = await client.post(f"{settings.OPENAI_BASE_URL}/chat/completions", json=body)
            r.raise_for_status()
            return r.json()["choices"][0]["message"]

        first = await call({"type": "function", "function": {"name": "get_order_status"}})
        messages.append(first)
        for tool_call in first["tool_calls"]:
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps(facts)})
        return (await call("none")).get("content")


@router.post("/ask")
async def ask(body: Ask, actor: Actor = Depends(require("customer"))):
    await rate_limit(f"support:{actor.id}", 20, 60)
    facts = await get_order_facts(actor, body.order_id)
    answer, source = template(facts), "template"
    if settings.OPENAI_API_KEY:
        try:
            text = await llm_answer(body.question, facts)
            if text and grounded(text, facts["status"]):
                answer, source = text, "llm"
        except Exception:
            log.warning("LLM call failed, using template", exc_info=True)
    return {"answer": answer, "order_id": facts["order_id"], "status": facts["status"], "delay_reason": facts["delay_reason"], "source": source, "tool_calls": [{"name": "get_order_status", "result": facts}]}


@router.get("/delays")
async def delays(actor: Actor = Depends(require("admin"))):
    async with Session() as db:
        orders = await db.scalars(select(Order).where(Order.status.not_in(["DELIVERED", "CANCELLED"])).order_by(Order.created_at).limit(200))
        report = []
        for o in orders.all():
            reason = classify(o, await expired_count(db, o.id))
            if reason != "ON_TIME":
                report.append({"order_id": o.id, "status": o.status, "delay_reason": reason})
    summary = {r: sum(x["delay_reason"] == r for x in report) for r in {x["delay_reason"] for x in report}}
    return {"summary": summary, "orders": report}
