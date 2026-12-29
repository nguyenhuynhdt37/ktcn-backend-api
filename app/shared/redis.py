import time
from collections.abc import AsyncGenerator

import redis.asyncio as aioredis
from loguru import logger

from app.core.config import settings

MAX_CONNECTIONS = 50
MAX_NOTIFICATION_CONNECTIONS = 200

# Global Redis connection pool
redis_pool: aioredis.ConnectionPool | None = None

# Mỗi tab quản trị đang mở giữ một kết nối suốt thời gian xem. Tách nhóm riêng để
# nhiều tab không chiếm hết chỗ của giới hạn đăng nhập, chatbot và bộ đếm.
notification_redis_pool: aioredis.ConnectionPool | None = None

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


def _create_pool(max_connections: int) -> aioredis.ConnectionPool:
    return aioredis.ConnectionPool.from_url(
        settings.REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
        max_connections=max_connections,
        socket_connect_timeout=0.3,
        socket_timeout=0.5,
    )


def init_redis() -> None:
    """
    Initializes the Redis connection pools with fail-fast socket timeouts.
    """
    global redis_pool, notification_redis_pool
    logger.info("Initializing Redis connection pool...")
    redis_pool = _create_pool(MAX_CONNECTIONS)
    notification_redis_pool = _create_pool(MAX_NOTIFICATION_CONNECTIONS)


async def close_redis() -> None:
    """
    Closes the Redis connection pools.
    """
    global redis_pool, notification_redis_pool
    if redis_pool:
        logger.info("Closing Redis connection pool...")
        await redis_pool.disconnect()
        redis_pool = None
    if notification_redis_pool:
        await notification_redis_pool.disconnect()
        notification_redis_pool = None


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


async def get_notification_redis() -> AsyncGenerator[aioredis.Redis, None]:
    """
    Redis client for long-lived notification streams, isolated from the main pool.
    """
    if notification_redis_pool is None:
        init_redis()

    client = aioredis.Redis(connection_pool=notification_redis_pool)
    try:
        yield client
    finally:
        await client.aclose()
