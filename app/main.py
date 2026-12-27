import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from app import auth, dispatch, errors, evalhooks, orders, payments, riders, support, tracking
from app.config import settings
from app.db import engine, init_db
from app.redis_client import redis
from app.seed import seed_demo


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db()
    if settings.DEMO_LOGINS:
        await seed_demo()
    await redis.ping()
    tasks = [asyncio.create_task(tracking.fan_out())]
    if settings.RUN_WORKER:
        tasks += dispatch.start()
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await redis.aclose()
    await engine.dispose()


app = FastAPI(title="Tomato Live", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
errors.register(app)
for module in (auth, orders, tracking, riders, payments, support, evalhooks):
    app.include_router(module.router)


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/docs")


@app.get("/health", tags=["health"])
async def health():
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    await redis.ping()
    return {"status": "ok"}
