import time
from collections.abc import AsyncGenerator

import redis.asyncio as aioredis
from loguru import logger

from app.core.config import settings

# Global Redis connection pool
redis_pool: aioredis.ConnectionPool | None = None

_REDIS_RETRY_COOLDOWN_SECONDS = 15.0
_redis_unavailable_until: float = 0.0


def is_redis_temporarily_unavailable() -> bool:
    return time.monotonic() < _redis_unavailable_until


def mark_redis_unavailable(cooldown: float = _REDIS_RETRY_COOLDOWN_SECONDS) -> None:
    global _redis_unavailable_until
    _redis_unavailable_until = time.monotonic() + cooldown


def mark_redis_available() -> None:
    global _redis_unavailable_until
    _redis_unavailable_until = 0.0


def init_redis() -> None:
    """
    Initializes the Redis connection pool with fail-fast socket timeouts.
    """
    global redis_pool
    logger.info("Initializing Redis connection pool...")
    redis_pool = aioredis.ConnectionPool.from_url(
        settings.REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
        max_connections=50,
        socket_connect_timeout=0.3,
        socket_timeout=0.5,
    )


async def close_redis() -> None:
    """
    Closes the Redis connection pool.
    """
    global redis_pool
    if redis_pool:
        logger.info("Closing Redis connection pool...")
        await redis_pool.disconnect()
        redis_pool = None


async def get_redis() -> AsyncGenerator[aioredis.Redis, None]:
    """
    Dependency injection provider for Redis async clients.
    """
    global redis_pool
    if redis_pool is None:
        init_redis()

    client = aioredis.Redis(connection_pool=redis_pool)
    try:
        yield client
    finally:
        await client.close()
