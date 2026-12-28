from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete

from app.modules.article import tasks
from app.modules.article.models import Article, ArticleStatus
from app.modules.category.models import Category
from tests.article_chunk_helpers import add_article, delete_added_articles

PORTAL = "/api/v1/portal/articles"


@pytest.fixture
async def db(db_session):
    yield db_session
    await delete_added_articles(db_session)


@pytest.fixture
async def category_id(db):
    category = Category()
    db.add(category)
    await db.commit()
    made = category.id
    yield made
    await delete_added_articles(db)
    await db.execute(delete(Category).where(Category.id == made))
    await db.commit()


async def visible(client, article) -> tuple[bool, bool]:
    """Bài có trong danh sách không, và có mở được trang chi tiết không."""
    found = (await client.get(PORTAL, params={"search": "zebrahethan", "lang": "vi"})).json()["items"]
    detail = await client.get(f"{PORTAL}/{article.slug['vi']}", params={"lang": "vi"})
    assert detail.status_code in (200, 404)
    return str(article.id) in [item["id"] for item in found], detail.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(("minutes", "shown"), [(-1, False), (60, True), (None, True)])
async def test_website_hides_only_expired_articles(client, db, minutes, shown):
    expire_at = None if minutes is None else datetime.now(UTC) + timedelta(minutes=minutes)
    article = await add_article(db, "<p>zebrahethan</p>", expire_at=expire_at)
    assert await visible(client, article) == (shown, shown)


@pytest.mark.asyncio
async def test_removing_the_expiry_date_shows_the_article_again(client, admin_headers, db, category_id):
    expired = datetime.now(UTC) - timedelta(minutes=1)
    article = await add_article(db, "<p>zebrahethan</p>", expire_at=expired, category_id=category_id)
    url = f"/api/v1/admin/articles/{article.id}"

    unrelated = await client.put(url, headers=admin_headers, json={"article_type": "news"})
    assert unrelated.status_code == 200, unrelated.text
    assert await visible(client, article) == (False, False)

    cleared = await client.put(url, headers=admin_headers, json={"expire_at": None})
    assert cleared.status_code == 200 and cleared.json()["expire_at"] is None
    assert await visible(client, article) == (True, True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("seconds", "values", "refreshes"),
    [(-30, {}, 1), (-600, {}, 0), (600, {}, 0), (-30, {"status": ArticleStatus.ARCHIVED}, 0)],
)
async def test_site_is_refreshed_when_an_article_has_just_expired(db, monkeypatch, seconds, values, refreshes):
    called = []
    monkeypatch.setattr(tasks.revalidation_service, "schedule", lambda: called.append(True))
    made = await add_article(db, "<p>x</p>", expire_at=datetime.now(UTC) + timedelta(seconds=seconds), **values)
    assert await db.get(Article, made.id)
    await tasks.refresh_site_after_expiry()
    assert len(called) == refreshes


@pytest.mark.asyncio
async def test_expiry_must_stay_after_the_publish_date_on_update(client, admin_headers, db, category_id):
    now = datetime.now(UTC)
    article = await add_article(
        db, "<p>x</p>", expire_at=now + timedelta(days=1), category_id=category_id
    )
    url = f"/api/v1/admin/articles/{article.id}"
    for body in (
        {"expire_at": (now - timedelta(days=30)).isoformat()},
        {"status": "SCHEDULED", "publish_at": (now + timedelta(days=2)).isoformat()},
    ):
        response = await client.put(url, headers=admin_headers, json=body)
        assert response.status_code == 400, response.text
    kept = await client.put(
        url, headers=admin_headers, json={"expire_at": (now + timedelta(days=3)).isoformat()}
    )
    assert kept.status_code == 200, kept.text
