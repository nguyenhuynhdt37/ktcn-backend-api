import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, func, select, update

import app.main as main
from app.core.database import SessionLocal
from app.modules.article.models import Article, ArticleStatus, ArticleTranslation
from app.modules.chatbot import article_index
from app.modules.chatbot.article_index import ArticleChunk, sync_article_chunks
from app.modules.language.models import Language
from tests.article_chunk_helpers import add_article, delete_added_articles


@pytest.fixture
async def db(db_session):
    """Chỉ mục đã khớp trước mỗi test; bài thử bị xóa sau test."""
    await sync_article_chunks(db_session)
    yield db_session
    await delete_added_articles(db_session)


async def chunks(db, article, lang="vi") -> list[str]:
    rows = await db.execute(
        select(ArticleChunk.content)
        .join(ArticleTranslation, ArticleTranslation.id == ArticleChunk.translation_id)
        .join(Language, Language.id == ArticleTranslation.language_id)
        .where(ArticleTranslation.article_id == article.id, Language.code == lang)
        .order_by(ArticleChunk.position)
    )
    return list(rows.scalars())


async def edit(db, article, lang="vi", **values):
    language = select(Language.id).where(Language.code == lang).scalar_subquery()
    await db.execute(
        update(ArticleTranslation)
        .where(ArticleTranslation.article_id == article.id, ArticleTranslation.language_id == language)
        .values(**values)
    )
    await db.commit()


@pytest.mark.asyncio
async def test_new_article_is_indexed_once(db):
    article = await add_article(db, "<p>" + "Câu về học phí. " * 200 + "</p>")
    assert await sync_article_chunks(db) == 1
    assert len(await chunks(db, article)) > 1
    assert await sync_article_chunks(db) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["content", "title", "excerpt"])
async def test_edited_article_is_indexed_again(db, field):
    article = await add_article(db, "<p>Nội dung cũ</p>", excerpt="Tóm tắt cũ")
    await sync_article_chunks(db)
    old = set(await db.scalars(select(ArticleChunk.id)))
    await edit(db, article, **{field: "<p>Vừa sửa xong</p>"})
    assert await sync_article_chunks(db) == 1
    vector = await db.scalar(
        select(ArticleChunk.search_vector).where(ArticleChunk.id.not_in(old), ArticleChunk.position == 0)
    )
    assert "'sua'" in vector


@pytest.mark.asyncio
async def test_views_do_not_reindex(db):
    article = await add_article(db, "<p>Nội dung</p>")
    await sync_article_chunks(db)
    await db.execute(update(Article).where(Article.id == article.id).values(view_count=99))
    await db.commit()
    assert await sync_article_chunks(db) == 0


@pytest.mark.asyncio
async def test_image_only_article_is_not_indexed_every_minute(db):
    old = set(await db.scalars(select(ArticleChunk.id)))
    article = await add_article(db, "<p><img src='/a.png'></p>", title="Lịch quắcquỳnh")
    assert await sync_article_chunks(db) == 1
    assert await chunks(db, article) == [""]
    vector = await db.scalar(select(ArticleChunk.search_vector).where(ArticleChunk.id.not_in(old)))
    assert "'quacquynh'" in vector
    assert await sync_article_chunks(db) == 0


@pytest.mark.asyncio
async def test_english_is_indexed_only_when_really_translated(db):
    article = await add_article(db, "<p>Học bổng</p>", "<p>Học bổng</p>")
    await sync_article_chunks(db)
    assert await chunks(db, article, "en") == []
    await edit(db, article, "en", content="<p>Scholarship</p>")
    assert await sync_article_chunks(db) == 1
    assert await chunks(db, article, "en") == ["Scholarship"]
    await edit(db, article, "en", content="<p>Học bổng</p>")
    assert await sync_article_chunks(db) == 1
    assert await chunks(db, article, "en") == []
    assert await chunks(db, article) == ["Học bổng"]


@pytest.mark.asyncio
async def test_english_only_article_is_indexed(db):
    article = await add_article(db, None, "<p>Scholarship</p>")
    await sync_article_chunks(db)
    assert await chunks(db, article, "en") == ["Scholarship"]


@pytest.mark.asyncio
async def test_unpublished_article_leaves_the_index(db):
    article = await add_article(db, "<p>Nội dung</p>")
    await sync_article_chunks(db)
    await db.execute(update(Article).where(Article.id == article.id).values(status=ArticleStatus.ARCHIVED))
    await db.commit()
    assert await sync_article_chunks(db) == 1
    assert await chunks(db, article) == []


@pytest.mark.asyncio
async def test_one_bad_article_does_not_block_the_others(db, monkeypatch):
    bad = await add_article(db, "<p>HỎNG</p>")
    good = await add_article(db, "<p>TỐT</p>")
    real = article_index.split_article

    def split(content, excerpt):
        if "HỎNG" in content:
            raise ValueError("hỏng")
        return real(content, excerpt)

    monkeypatch.setattr(article_index, "split_article", split)
    assert await sync_article_chunks(db) == 1
    assert await chunks(db, bad) == [] and await chunks(db, good) == ["TỐT"]
    monkeypatch.undo()
    assert await sync_article_chunks(db) == 1
    assert await chunks(db, bad) == ["HỎNG"]


@pytest.mark.asyncio
async def test_failed_reindex_keeps_the_old_chunks(db, monkeypatch):
    article = await add_article(db, "<p>Bản cũ</p>")
    await sync_article_chunks(db)
    await edit(db, article, content="<p>Bản mới</p>")

    with monkeypatch.context() as patch:
        patch.setattr(article_index, "search_words", lambda text: 1 / 0)
        assert await sync_article_chunks(db) == 0
    assert await chunks(db, article) == ["Bản cũ"]


@pytest.mark.asyncio
async def test_deleting_a_translation_deletes_its_chunks(db):
    article = await add_article(db, "<p>Nội dung</p>")
    await sync_article_chunks(db)
    translation = await db.scalar(select(ArticleTranslation.id).where(ArticleTranslation.article_id == article.id))
    await db.execute(delete(Article).where(Article.id == article.id))
    await db.commit()
    assert await db.scalar(select(func.count()).select_from(ArticleChunk).where(ArticleChunk.translation_id == translation)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["unpublished", "english_became_a_copy"])
async def test_article_that_stops_qualifying_during_the_run_is_not_indexed(db, monkeypatch, change):
    now = datetime.now(UTC)
    await add_article(db, "<p>Bài trước</p>", publish_at=now - timedelta(days=2))
    late = await add_article(db, "<p>Học bổng</p>", "<p>Scholarship</p>", publish_at=now - timedelta(days=1))
    real, calls = article_index._index, []

    async def index(session, translation_id):
        if not calls:
            async with SessionLocal() as other:
                if change == "unpublished":
                    await other.execute(
                        update(Article).where(Article.id == late.id).values(status=ArticleStatus.ARCHIVED)
                    )
                    await other.commit()
                else:
                    await edit(other, late, "en", content="<p>Học bổng</p>")
        calls.append(translation_id)
        await real(session, translation_id)

    monkeypatch.setattr(article_index, "_index", index)
    await sync_article_chunks(db)
    assert len(calls) == 3
    assert await chunks(db, late, "en") == []
    assert await chunks(db, late) == ([] if change == "unpublished" else ["Học bổng"])


@pytest.mark.asyncio
async def test_the_running_app_indexes_articles_and_stops_cleanly(db, monkeypatch):
    article = await add_article(db, "<p>Nội dung mới</p>")
    monkeypatch.setattr(main, "init_redis", lambda: None)
    monkeypatch.setattr(main, "close_redis", AsyncMock())
    monkeypatch.setattr(main, "engine", SimpleNamespace(dispose=AsyncMock()))
    monkeypatch.setattr(main.translation_service, "warmup", lambda: None)
    started = []
    from app.modules.article import tasks

    start = tasks.start_chatbot_index_scheduler
    monkeypatch.setattr(tasks, "start_chatbot_index_scheduler", lambda: started.append(start()) or started[0])

    async with main.app.router.lifespan_context(main.app):
        [job] = started[0].get_jobs()
        assert job.trigger.interval == timedelta(minutes=1)
        for _ in range(100):
            if await chunks(db, article):
                break
            await db.rollback()
            await asyncio.sleep(0.05)
        assert await chunks(db, article) == ["Nội dung mới"]
    await asyncio.sleep(0)
    assert not started[0].running
