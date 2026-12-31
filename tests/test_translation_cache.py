"""Bản dịch phải được lưu lại và dùng lại qua Redis."""

from types import SimpleNamespace

import pytest

from app.modules.translation import service as service_module
from app.modules.translation.schemas.common import TranslationContext
from app.modules.translation.service import TranslationService
from app.shared import redis as redis_shared


class FakeRedis:
    """Redis trong bộ nhớ, ghi lại pool mà service truyền vào."""

    store: dict[str, str] = {}
    pools: list[object] = []

    def __init__(self, connection_pool):
        self.pools.append(connection_pool)

    async def get(self, key):
        return self.store.get(key)

    async def setex(self, key, ttl, value):
        assert ttl > 0
        self.store[key] = value

    async def aclose(self):
        pass


@pytest.fixture
def translator(monkeypatch):
    svc = TranslationService()
    svc.calls = 0
    svc.scope = "ai-1"

    async def ask(prompt, instruction, target, actor):
        svc.calls += 1
        return "<p>Hello</p>" if "HTML" in prompt else f"Hello {svc.calls}"

    async def target(task):
        return SimpleNamespace(cache_scope=svc.scope)

    # Pool được tạo sau khi service đã import, giống lúc ứng dụng khởi động
    pool = object()
    FakeRedis.store, FakeRedis.pools = {}, []
    monkeypatch.setattr(redis_shared, "redis_pool", pool)
    monkeypatch.setattr(service_module.aioredis, "Redis", FakeRedis)
    monkeypatch.setattr(svc, "_ask", ask)
    monkeypatch.setattr(service_module, "resolve_target", target)
    svc.pool = pool
    return svc


@pytest.mark.asyncio
async def test_second_translation_comes_from_cache(translator):
    text = "Xin chào các bạn"
    first = await translator.translate_text(text, ["en"])
    assert await translator.translate_text(text, ["en"]) == first
    assert translator.calls == 1
    assert set(FakeRedis.pools) == {translator.pool}

    batch = await translator.translate_batch([text], ["en"])
    assert batch[0]["en"] == first["en"]
    assert translator.calls == 1


@pytest.mark.asyncio
async def test_html_is_cached(translator):
    first = await translator.translate_html("<p>Xin chào</p>", ["en"])
    assert await translator.translate_html("<p>Xin chào</p>", ["en"]) == first
    assert translator.calls == 1


@pytest.mark.asyncio
async def test_context_ai_and_glossary_do_not_share_cache(translator, monkeypatch):
    await translator.translate_text("Xin chào", ["en"])
    await translator.translate_text("Xin chào", ["en"], TranslationContext.ARTICLE_TITLE)
    translator.scope = "ai-2"
    await translator.translate_text("Xin chào", ["en"])
    monkeypatch.setattr(service_module, "GLOSSARY_VERSION", "moi")
    await translator.translate_text("Xin chào", ["en"])
    assert translator.calls == 4


@pytest.mark.asyncio
async def test_translation_works_without_redis(translator, monkeypatch):
    monkeypatch.setattr(redis_shared, "redis_pool", None)
    assert (await translator.translate_text("Xin chào", ["en"]))["en"] == "Hello 1"
    assert FakeRedis.pools == []
