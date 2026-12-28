from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update

from app.modules.article.models import Article, ArticleStatus, ArticleTranslation
from app.modules.category.models import Category, CategoryTranslation
from app.modules.chatbot import article_search
from app.modules.chatbot.article_index import sync_article_chunks
from app.modules.chatbot.article_search import (
    NEWS_CATEGORY_SLUG,
    latest_news,
    search_articles,
    search_chunks,
)
from tests.article_chunk_helpers import add_article, delete_added_articles, language_id

NOW = datetime.now(UTC)
HOUR = timedelta(hours=1)


@pytest.fixture
async def db(db_session):
    yield db_session
    await delete_added_articles(db_session)


@pytest.fixture
async def news(db):
    """Chuyên mục tin tức: dùng lại nếu database đã có."""
    found = await db.scalar(
        select(CategoryTranslation.category_id)
        .where(
            CategoryTranslation.slug == NEWS_CATEGORY_SLUG,
            CategoryTranslation.language_id == await language_id(db, "vi"),
        )
        .limit(1)
    )
    if found:
        yield found
        return
    category = Category()
    db.add(category)
    await db.flush()
    made = category.id
    db.add(
        CategoryTranslation(
            category_id=made, language_id=await language_id(db, "vi"), name="Tin tức", slug=NEWS_CATEGORY_SLUG
        )
    )
    await db.commit()
    yield made
    await db.rollback()
    await db.execute(delete(Category).where(Category.id == made))
    await db.commit()


async def find(db, question="zebravang", lang="vi", limit=5):
    return await search_chunks(db, question, lang, limit)


HIDDEN = {
    "nháp": {"is_draft": True},
    **{f"trạng thái {s.name}": {"status": s} for s in ArticleStatus if s is not ArticleStatus.PUBLISHED},
    "hẹn giờ": {"status": ArticleStatus.SCHEDULED, "publish_at": NOW + HOUR},
    "đã xuất bản nhưng chưa tới giờ": {"publish_at": NOW + HOUR},
    "không có giờ đăng": {"publish_at": None},
    "đã xóa": {"deleted_at": NOW - HOUR},
    "hết hạn": {"expire_at": NOW - HOUR},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("values", HIDDEN.values(), ids=HIDDEN.keys())
async def test_hidden_articles_are_never_used_even_with_a_stale_index(db, news, values):
    published = NOW + timedelta(days=3650)  # đứng đầu "tin mới nhất" nếu điều kiện bị bỏ sót
    article = await add_article(db, "<p>zebravang</p>", category_id=news, published_at=published)
    await sync_article_chunks(db)
    assert len(await find(db)) == 1
    assert (await latest_news(db, "vi", 1))[0].url.endswith(article.slug["vi"])
    await db.execute(update(Article).where(Article.id == article.id).values(**values))
    await db.commit()  # chưa đồng bộ lại: đoạn vẫn còn trong bảng
    assert await find(db) == []
    assert not any(item.url.endswith(article.slug["vi"]) for item in await latest_news(db, "vi", 50))


@pytest.mark.asyncio
async def test_expiry_boundary(db, monkeypatch):
    moment = datetime(2030, 1, 1, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    article = await add_article(db, "<p>zebravang</p>")
    await sync_article_chunks(db)
    monkeypatch.setattr(article_search, "datetime", Clock)
    for expire_at, shown in ((None, 1), (moment, 0), (moment + timedelta(microseconds=1), 1)):
        await db.execute(update(Article).where(Article.id == article.id).values(expire_at=expire_at))
        assert len(await find(db)) == shown


@pytest.mark.asyncio
async def test_unaccented_question_finds_accented_text_and_title(db):
    await add_article(db, "<p>Zebravàng học phí</p>", title="Đợt xét quắcquỳnh")
    await sync_article_chunks(db)
    [found] = await find(db, "zebravang")
    assert found.excerpt == "Zebravàng học phí" and found.published == f"{NOW - timedelta(days=1):%d/%m/%Y}"
    assert await find(db, "QUACQUYNH?") == [found]


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["", "' & | ! :*", "<-> ()", "\\", "''' OR 1=1 --", "a:* & !b | (c", "你好", "%_%"])
async def test_special_characters_are_harmless(db, question):
    await find(db, question)
    assert await find(db, "?!…") == []


@pytest.mark.asyncio
async def test_better_match_ranks_first_and_ties_are_stable(db):
    await add_article(db, "<p>zebravang</p>", title="Một")
    await add_article(db, "<p>zebravang meobac</p>", title="Hai")
    await add_article(db, "<p>zebravang</p>", title="Ba")
    await sync_article_chunks(db)
    titles = [item.title for item in await find(db, "zebravang meobac")]
    assert titles[0] == "Hai"
    assert [item.title for item in await find(db, "zebravang meobac")] == titles
    assert len(await find(db, "zebravang", limit=2)) == 2


@pytest.mark.asyncio
async def test_each_article_is_used_in_one_language(db):
    real = await add_article(db, "<p>zebravang học bổng</p>", "<p>zebravang scholarship</p>", title="Thật")
    copy = await add_article(db, "<p>zebravang học phí</p>", "<p>zebravang học phí</p>", title="Sao")
    only_vi = await add_article(db, "<p>zebravang ký túc xá</p>", title="Riêng")
    await sync_article_chunks(db)

    english = {item.url: item for item in await find(db, lang="en")}
    assert set(english) == {f"/en/{real.slug['en']}", f"/en/{copy.slug['en']}", f"/vi/{only_vi.slug['vi']}"}
    assert english[f"/en/{real.slug['en']}"].excerpt == "zebravang scholarship"
    assert english[f"/en/{real.slug['en']}"].title == "Thật EN"
    assert english[f"/en/{copy.slug['en']}"].excerpt == "zebravang học phí"
    assert english[f"/en/{copy.slug['en']}"].title == "Sao EN (in Vietnamese)"
    assert english[f"/vi/{only_vi.slug['vi']}"].title == "Riêng (in Vietnamese)"

    vietnamese = await find(db)
    assert {item.url for item in vietnamese} == {f"/vi/{a.slug['vi']}" for a in (real, copy, only_vi)}
    assert not any("scholarship" in item.excerpt for item in vietnamese)


@pytest.mark.asyncio
async def test_latest_news_uses_dates_and_one_language(db, news):
    future = NOW + timedelta(days=3650)
    older = await add_article(db, "<p>a</p>", "<p>b</p>", category_id=news, published_at=future, excerpt="Tóm tắt")
    newer = await add_article(db, "<p>c</p>", "<p>c</p>", category_id=news, published_at=future + HOUR, title="Mới")
    await add_article(db, "<p>d</p>", published_at=future + 2 * HOUR, title="Không phải tin tức")
    found = await search_articles(db, "Có tin gì mới nhất?", "vi")
    assert [item.url for item in found[:2]] == [f"/vi/{newer.slug['vi']}", f"/vi/{older.slug['vi']}"]
    assert [item.excerpt for item in found[:2]] == ["Mới", "Tóm tắt"]
    found = await search_articles(db, "What is the latest news?", "en")
    assert [item.url for item in found[:2]] == [f"/en/{newer.slug['en']}", f"/en/{older.slug['en']}"]
    assert [item.title for item in found[:2]] == ["Mới EN (in Vietnamese)", "Bài thử EN"]
    assert len({item.url for item in found}) == len(found)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("excerpt", "sent"),
    [
        ('<p>Thông báo</p><span style="display:none">ẨN</span>', "Thông báo"),
        ("<p> &nbsp; </p>", "Bài thử"),
        (None, "Bài thử"),
        ("dài " * 5000, ("dài " * 5000)[:300]),
    ],
)
async def test_latest_news_sends_a_short_visible_summary(db, news, excerpt, sent):
    await add_article(db, "<p>a</p>", category_id=news, published_at=NOW + timedelta(days=3650), excerpt=excerpt)
    assert (await latest_news(db, "vi", 1))[0].excerpt == sent


@pytest.mark.asyncio
async def test_latest_news_ignores_the_same_slug_in_another_language(db, news):
    other = Category()
    db.add(other)
    await db.flush()
    made = other.id
    english = await language_id(db, "en")
    taken = await db.scalar(
        select(CategoryTranslation.category_id).where(
            CategoryTranslation.slug == NEWS_CATEGORY_SLUG, CategoryTranslation.language_id == english
        )
    )
    assert taken is None, "dữ liệu thử đã có slug này ở bản tiếng Anh"
    db.add(CategoryTranslation(category_id=made, language_id=english, name="Other", slug=NEWS_CATEGORY_SLUG))
    await db.commit()
    try:
        article = await add_article(db, "<p>a</p>", category_id=made, published_at=NOW + timedelta(days=3650))
        found = await latest_news(db, "vi", 50)
        assert not any(item.url.endswith(article.slug["vi"]) for item in found)
    finally:
        await delete_added_articles(db)
        await db.execute(delete(Category).where(Category.id == made))
        await db.commit()


@pytest.mark.asyncio
async def test_edited_article_is_not_quoted_from_the_old_index(db):
    article = await add_article(db, "<p>zebravang 10 triệu</p>")
    await sync_article_chunks(db)
    assert len(await find(db)) == 1
    await db.execute(
        update(ArticleTranslation)
        .where(ArticleTranslation.article_id == article.id)
        .values(content="<p>zebravang 12 triệu</p>")
    )
    await db.commit()  # chưa lập chỉ mục lại
    assert await find(db) == []
    await sync_article_chunks(db)
    assert [item.excerpt for item in await find(db)] == ["zebravang 12 triệu"]
