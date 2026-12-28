"""Bài viết mẫu cho test chỉ mục và tìm kiếm của chatbot."""
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import delete, select

from app.modules.article.models import Article, ArticleStatus, ArticleTranslation
from app.modules.language.models import Language


async def language_id(db, code: str) -> uuid.UUID:
    found = await db.scalar(select(Language.id).where(Language.code == code))
    if found is None:
        found = uuid.uuid4()
        db.add(Language(id=found, code=code, name=code))
        await db.flush()
    return found


async def add_article(db, vi: str | None, en: str | None = None, *, title="Bài thử", excerpt=None, **values) -> SimpleNamespace:
    """Tạo bài công khai; `vi`, `en` là nội dung HTML của từng bản dịch. Trả về id và slug từng ngôn ngữ."""
    now = datetime.now(UTC)
    article = Article(
        **{
            "id": uuid.uuid4(),
            "status": ArticleStatus.PUBLISHED,
            "is_draft": False,
            "publish_at": now - timedelta(days=1),
            "published_at": now - timedelta(days=1),
            **values,
        }
    )
    db.add(article)
    db.info.setdefault("made_articles", []).append(article.id)
    await db.flush()
    for code, content in (("vi", vi), ("en", en)):
        if content is not None:
            db.add(
                ArticleTranslation(
                    article_id=article.id,
                    language_id=await language_id(db, code),
                    title=title if code == "vi" else f"{title} EN",
                    slug=f"thu-{code}-{article.id.hex}",
                    excerpt=excerpt,
                    content=content,
                )
            )
    made = SimpleNamespace(id=article.id, slug={code: f"thu-{code}-{article.id.hex}" for code in ("vi", "en")})
    await db.commit()
    return made


async def delete_added_articles(db) -> None:
    """Chỉ xóa đúng các bài do `add_article` tạo trong phiên này."""
    await db.rollback()
    await db.execute(delete(Article).where(Article.id.in_(db.info.pop("made_articles", []))))
    await db.commit()
