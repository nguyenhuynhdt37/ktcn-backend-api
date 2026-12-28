"""Chọn các đoạn bài viết công khai, còn hạn để gửi cho AI."""
import re
from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy import func, literal_column, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.article.models import Article, ArticleTranslation
from app.modules.article.repositories.query_builder import (
    not_expired,
    public_article_conditions,
)
from app.modules.category.models import CategoryTranslation
from app.modules.chatbot.article_chunks import search_words, visible_line
from app.modules.chatbot.article_index import SOURCE_HASH, ArticleChunk, untranslated
from app.modules.chatbot.guard import fold
from app.modules.chatbot.knowledge import page_url
from app.modules.chatbot.prompt import ArticleSnippet
from app.modules.language.models import Language

# Chuyên mục tin tức của website (các chuyên mục khác chứa trang tĩnh, lịch tuần...).
NEWS_CATEGORY_SLUG = "tin-tuc-va-su-kien"
# Đo 28/12/2026 trên 33 câu có đáp án: 5 đoạn trả lời đúng 22 câu, 3 đoạn đúng 19; không câu nào bịa số liệu.
CHUNK_LIMIT = 5
SUMMARY_CHARS = 300
_IN_VIETNAMESE = " (in Vietnamese)"  # ghi ở nguồn khi người hỏi dùng tiếng Anh
_LATEST = re.compile(r"moi nhat|gan day|moi dang|latest|recent|newest")
_SIMPLE = literal_column("'simple'::regconfig")


async def search_articles(db: AsyncSession, question: str, lang: str) -> list[ArticleSnippet]:
    """Bài viết gửi cho AI: tin mới đăng nếu người dùng hỏi tin mới, còn lại là các đoạn liên quan nhất."""
    async with db.begin_nested():  # truy vấn lỗi thì phần còn lại của lượt hỏi vẫn dùng được kết nối này
        if _LATEST.search(fold(question)):
            return await latest_news(db, lang, CHUNK_LIMIT)
        return await search_chunks(db, question, lang, CHUNK_LIMIT)


async def search_chunks(db: AsyncSession, question: str, lang: str, limit: int) -> list[ArticleSnippet]:
    """Các đoạn có chung từ với câu hỏi, xếp theo `ts_rank`."""
    words = list(dict.fromkeys(search_words(question)))  # chỉ gồm a-z, 0-9 nên không phá được cú pháp tsquery
    if not words:
        return []
    query = func.to_tsquery(_SIMPLE, " | ".join(words))
    return await _snippets(
        db,
        lang,
        lambda statement: statement.add_columns(ArticleChunk.content)
        .join(ArticleChunk, ArticleChunk.translation_id == ArticleTranslation.id)
        # Bài vừa sửa mà chưa lập chỉ mục lại thì bỏ qua, để không trích nội dung đã bị sửa hoặc xóa.
        .where(ArticleChunk.search_vector.op("@@")(query), ArticleChunk.source_hash == SOURCE_HASH)
        .order_by(func.ts_rank(ArticleChunk.search_vector, query).desc(), ArticleChunk.id)
        .limit(limit),
    )


async def latest_news(db: AsyncSession, lang: str, limit: int) -> list[ArticleSnippet]:
    """Tiêu đề và tóm tắt của các tin mới đăng nhất, không cần từ khóa."""
    vi = aliased(Language)  # slug chỉ duy nhất trong một ngôn ngữ
    news = (
        select(CategoryTranslation.category_id)
        .join(vi, vi.id == CategoryTranslation.language_id)
        .where(CategoryTranslation.slug == NEWS_CATEGORY_SLUG, vi.code == "vi")
    )
    found = await _snippets(
        db,
        lang,
        lambda statement: statement.add_columns(ArticleTranslation.excerpt)
        .where(Article.category_id.in_(news))
        .order_by(func.coalesce(Article.published_at, Article.publish_at).desc(), Article.id)
        .limit(limit),
    )
    return [replace(item, excerpt=visible_line(item.excerpt)[:SUMMARY_CHARS] or item.title) for item in found]


async def public_articles(db: AsyncSession, urls: Collection[str], lang: str) -> list[ArticleSnippet]:
    """Trong các đường dẫn đã trả lời trước đây, những bài hiện vẫn công khai và còn hạn (không kèm nội dung)."""
    parts = [url.split("/", 2) for url in urls]  # "/vi/slug" -> ["", "vi", "slug"]
    now = datetime.now(UTC)
    rows = await db.execute(
        select(
            or_(Language.code == "vi", untranslated()),
            Language.code,
            ArticleTranslation.title,
            ArticleTranslation.slug,
            Article.published_at,
            Article.publish_at,
        )
        .select_from(ArticleTranslation)
        .join(Article, Article.id == ArticleTranslation.article_id)
        .join(Language, Language.id == ArticleTranslation.language_id)
        .where(
            *public_article_conditions(now),
            not_expired(now),
            tuple_(Language.code, ArticleTranslation.slug).in_([(lang, slug) for _, lang, slug in parts]),
        )
    )
    return [
        ArticleSnippet(
            title=f"{title}{_IN_VIETNAMESE}" if lang == "en" and vietnamese else title,
            url=page_url("article", slug, code),
            excerpt="",
            published=f"{published_at or publish_at:%d/%m/%Y}",
        )
        for vietnamese, code, title, slug, published_at, publish_at in rows
    ]


async def _snippets(db: AsyncSession, lang: str, refine) -> list[ArticleSnippet]:
    """Chạy truy vấn trên các bài công khai, còn hạn; mỗi bài chỉ dùng một ngôn ngữ."""
    now = datetime.now(UTC)
    statement = (
        select(
            Language.code, ArticleTranslation.title, ArticleTranslation.slug, Article.published_at, Article.publish_at
        )
        .select_from(Article)
        .join(ArticleTranslation, ArticleTranslation.article_id == Article.id)
        .join(Language, Language.id == ArticleTranslation.language_id)
        .where(*public_article_conditions(now), not_expired(now))
    )
    if lang == "en":
        # Bài đã dịch thật thì dùng bản tiếng Anh; bài khác dùng nội dung tiếng Việt, kèm link /en/ nếu trang đó có.
        english, en = aliased(ArticleTranslation), aliased(Language)
        en_id = select(en.id).where(en.code == "en").scalar_subquery()
        statement = statement.outerjoin(
            english, (english.article_id == Article.id) & (english.language_id == en_id)
        ).where(
            or_(
                (Language.code == "en") & ~untranslated(),
                (Language.code == "vi") & or_(english.id.is_(None), untranslated()),
            )
        )
        statement = statement.add_columns(english.title, english.slug)
    else:
        statement = statement.where(Language.code == "vi").add_columns(literal_column("NULL"), literal_column("NULL"))

    snippets = []
    for code, title, slug, published_at, publish_at, en_title, en_slug, text in await db.execute(refine(statement)):
        url = page_url("article", slug, code)
        if lang == "en" and code == "vi":
            title = f"{en_title or title}{_IN_VIETNAMESE}"
            url = page_url("article", en_slug, "en") if en_slug else url
        snippets.append(
            ArticleSnippet(title=title, url=url, excerpt=text, published=f"{published_at or publish_at:%d/%m/%Y}")
        )
    return snippets
