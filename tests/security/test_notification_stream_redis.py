"""Luồng thông báo của trang quản trị không được làm cạn kết nối Redis.

Dùng máy chủ Redis giả nên chạy được mà không cần Redis thật.
"""

import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.modules.notification.routers import notification_stream
from app.shared import redis as redis_shared


async def _handle(reader, writer):
    try:
        while line := await reader.readline():
            args = []
            for _ in range(int(line[1:])):
                size = int((await reader.readline())[1:])
                args.append((await reader.readexactly(size + 2))[:-2])
            command = args[0].lower()
            if command in (b"subscribe", b"unsubscribe"):
                name = args[1]
                writer.write(
                    b"*3\r\n$%d\r\n%s\r\n$%d\r\n%s\r\n:1\r\n"
                    % (len(command), command, len(name), name)
                )
            else:
                writer.write(b"+PONG\r\n" if command == b"ping" else b"+OK\r\n")
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


@asynccontextmanager
async def _fake_redis(monkeypatch):
    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(
        redis_shared.settings, "REDIS_URL", f"redis://127.0.0.1:{port}/0"
    )
    redis_shared.init_redis()
    try:
        yield
    finally:
        await redis_shared.close_redis()
        server.close()


async def _open_stream(ready: asyncio.Event, closed: asyncio.Event) -> list[bytes]:
    """Mở luồng như trình duyệt; đặt `closed` là đóng tab."""
    chunks: list[bytes] = []

    async def receive():
        await closed.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message.get("body"):
            chunks.append(message["body"])
            ready.set()

    dependency = redis_shared.get_notification_redis()
    client = await anext(dependency)
    response = await notification_stream(
        current_user=SimpleNamespace(id=uuid.uuid4()), redis_client=client
    )
    await dependency.aclose()
    await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
    return chunks


async def _ping_main_pool() -> bool:
    dependency = redis_shared.get_redis()
    client = await anext(dependency)
    try:
        return await client.ping()
    finally:
        await dependency.aclose()


@pytest.mark.asyncio
async def test_closing_tabs_returns_every_connection(monkeypatch):
    async with _fake_redis(monkeypatch):
        for _ in range(redis_shared.MAX_CONNECTIONS + 10):
            ready, closed = asyncio.Event(), asyncio.Event()
            tab = asyncio.create_task(_open_stream(ready, closed))
            await asyncio.wait_for(ready.wait(), 5)
            closed.set()
            chunks = await asyncio.wait_for(tab, 5)
            assert chunks[0].startswith(b"event: ready")
        assert not redis_shared.notification_redis_pool._in_use_connections
        assert await _ping_main_pool()


@pytest.mark.asyncio
async def test_exhausted_streams_do_not_affect_other_features(monkeypatch):
    monkeypatch.setattr(redis_shared, "MAX_NOTIFICATION_CONNECTIONS", 3)

    async with _fake_redis(monkeypatch):
        closed = asyncio.Event()
        readies = [asyncio.Event() for _ in range(3)]
        tabs = [asyncio.create_task(_open_stream(r, closed)) for r in readies]
        await asyncio.wait_for(asyncio.gather(*(r.wait() for r in readies)), 5)

        # Tab thứ tư hết chỗ: kết thúc êm và hẹn trình duyệt thử lại sau.
        extra = await asyncio.wait_for(
            _open_stream(asyncio.Event(), asyncio.Event()), 5
        )
        assert extra == [b"retry: 30000\n\n"]
        assert await _ping_main_pool()

        closed.set()
        await asyncio.wait_for(asyncio.gather(*tabs), 5)
        assert not redis_shared.notification_redis_pool._in_use_connections


@pytest.mark.asyncio
async def test_main_pool_is_still_capped(monkeypatch):
    async with _fake_redis(monkeypatch):
        main = redis_shared.redis_pool
        streams = redis_shared.notification_redis_pool
        assert main is not streams
        assert main.max_connections == redis_shared.MAX_CONNECTIONS == 50
        assert streams.max_connections == 200
    assert redis_shared.redis_pool is None
    assert redis_shared.notification_redis_pool is None


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["get_redis", "get_notification_redis"])
async def test_dependency_creates_pool_when_missing(monkeypatch, name):
    async with _fake_redis(monkeypatch):
        await redis_shared.close_redis()
        dependency = getattr(redis_shared, name)()
        assert await (await anext(dependency)).ping()
        await dependency.aclose()
