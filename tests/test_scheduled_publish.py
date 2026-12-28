import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select

import app.main as main
from app.core.database import SessionLocal
from app.modules.article import tasks
from app.modules.article.models import Article, ArticleStatus
from app.modules.audit.models import AuditLog
from app.modules.auth.models import User
from tests.article_chunk_helpers import add_article, delete_added_articles


@pytest.fixture
async def db(db_session):
    yield db_session
    await delete_added_articles(db_session)


async def schedule(db, minutes: int, **values) -> Article:
    made = await add_article(
        db,
        "<p>Bài hẹn giờ</p>",
        **{
            "status": ArticleStatus.SCHEDULED,
            "publish_at": datetime.now(UTC) + timedelta(minutes=minutes),
            "published_at": None,
            **values,
        },
    )
    return await db.get(Article, made.id)


@pytest.mark.asyncio
async def test_only_due_articles_are_published(db, monkeypatch):
    refreshed = []
    monkeypatch.setattr(tasks.revalidation_service, "schedule", lambda: refreshed.append(True))
    due = await schedule(db, -1)
    later = await schedule(db, 60)
    draft = await schedule(db, -1, is_draft=True)
    deleted = await schedule(db, -1, deleted_at=datetime.now(UTC))

    await tasks.auto_publish_scheduled_articles()

    for article in (due, later, draft, deleted):
        await db.refresh(article)
    assert due.status == ArticleStatus.PUBLISHED and due.published_at
    assert {later.status, draft.status, deleted.status} == {ArticleStatus.SCHEDULED}
    assert refreshed == [True]

    await tasks.auto_publish_scheduled_articles()
    assert refreshed == [True]


@pytest.mark.asyncio
async def test_publishing_is_logged_under_superadmin(db):
    admin = await db.scalar(select(User).where(User.username == "superadmin"))
    created = admin is None
    if created:
        admin = User(username="superadmin", email="superadmin@example.com", password_hash="x", full_name="Super Admin")
        db.add(admin)
        await db.commit()
    admin_id = admin.id
    article = await schedule(db, -1)
    article_id = article.id
    try:
        await tasks.auto_publish_scheduled_articles()
        await db.refresh(article)
        assert article.status == ArticleStatus.PUBLISHED
        log = await db.scalar(select(AuditLog).where(AuditLog.target_id == article_id))
        assert log.action == "ARTICLE_AUTO_PUBLISHED" and log.actor_id == admin_id
    finally:
        await db.execute(delete(AuditLog).where(AuditLog.target_id == article_id))
        if created:
            await db.execute(delete(User).where(User.id == admin_id))
        await db.commit()


@pytest.mark.asyncio
async def test_article_being_published_elsewhere_is_skipped(db):
    article = await schedule(db, -1)
    async with SessionLocal() as other:
        await other.execute(select(Article.id).where(Article.id == article.id).with_for_update())
        await asyncio.wait_for(tasks.auto_publish_scheduled_articles(), 5)
        await db.refresh(article)
        assert article.status == ArticleStatus.SCHEDULED
        await db.rollback()


@pytest.mark.asyncio
async def test_app_publishes_due_articles_while_running(db, monkeypatch):
    started = []
    start = tasks.start_article_scheduler
    monkeypatch.setattr(tasks, "start_article_scheduler", lambda: started.append(start()) or started[0])
    article = await schedule(db, -1)

    async with main.app.router.lifespan_context(main.app):
        assert [job.trigger.interval for job in started[0].get_jobs()] == [timedelta(minutes=1)] * 2
        for _ in range(100):
            await db.refresh(article)
            if article.status == ArticleStatus.PUBLISHED:
                break
            await db.rollback()
            await asyncio.sleep(0.05)
        assert article.status == ArticleStatus.PUBLISHED
    await asyncio.sleep(0)
    assert not started[0].running
