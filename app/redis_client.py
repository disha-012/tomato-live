from redis.asyncio import BlockingConnectionPool, Redis

from app.config import settings
from app.errors import AppError

redis = Redis(
    connection_pool=BlockingConnectionPool.from_url(
        settings.REDIS_URL, decode_responses=True, max_connections=20, timeout=10
    )
)


async def rate_limit(key: str, limit: int, window: int):
    async with redis.pipeline() as pipe:
        pipe.set(f"rl:{key}", 0, ex=window, nx=True)
        pipe.incr(f"rl:{key}")
        count = (await pipe.execute())[1]
    if count > limit:
        raise AppError(429, "RATE_LIMITED", "Too many requests")
