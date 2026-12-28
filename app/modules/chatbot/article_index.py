"""Chỉ mục bài viết của chatbot: bảng các đoạn và việc đồng bộ với bài đang công khai."""
import asyncio
import uuid
from datetime import UTC, datetime

from loguru import logger
from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Identity,
    Integer,
    String,
    Text,
    UniqueConstraint,
    bindparam,
    delete,
    func,
    insert,
    literal_column,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, aliased, mapped_column

from app.common.models.base import Base
from app.modules.article.models import Article, ArticleTranslation
from app.modules.article.repositories.query_builder import public_article_conditions
from app.modules.chatbot.article_chunks import (
    CHUNKER_VERSION,
    search_words,
    split_article,
)
from app.modules.language.models import Language


class ArticleChunk(Base):
    """Một đoạn của một bản dịch bài viết. Dữ liệu dẫn xuất: xóa hết thì lần đồng bộ sau tạo lại."""

    __tablename__ = "article_chunks"
    __table_args__ = (UniqueConstraint("translation_id", "position", name="uq_article_chunks_translation_position"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    translation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("article_translations.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    search_vector: Mapped[str] = mapped_column(TSVECTOR, nullable=False)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)


_SIMPLE = literal_column("'simple'::regconfig")
SOURCE_HASH = func.encode(
    func.sha256(
        func.convert_to(
            func.concat_ws(
                "\x1f",
                str(CHUNKER_VERSION),
                ArticleTranslation.title,
                func.coalesce(ArticleTranslation.excerpt, ""),
                ArticleTranslation.content,
            ),
            "UTF8",
        )
    ),
    "hex",
)


def untranslated():
    """Điều kiện theo `Article`: bản tiếng Anh chỉ là bản sao của nội dung tiếng Việt."""
    vietnamese, english = aliased(ArticleTranslation), aliased(ArticleTranslation)
    vi, en = aliased(Language), aliased(Language)
    return (
        select(literal_column("1"))
        .select_from(vietnamese)
        .join(vi, (vi.id == vietnamese.language_id) & (vi.code == "vi"))
        .join(english, (english.article_id == vietnamese.article_id) & (english.content == vietnamese.content))
        .join(en, (en.id == english.language_id) & (en.code == "en"))
        .where(vietnamese.article_id == Article.id)
        .correlate(Article)
        .exists()
    )


def _wanted(*columns):
    """Bản tiếng Việt của bài công khai, và bản tiếng Anh nếu đã được dịch thật."""
    return (
        select(*columns)
        .select_from(ArticleTranslation)
        .join(Article, Article.id == ArticleTranslation.article_id)
        .join(Language, Language.id == ArticleTranslation.language_id)
        .where(
            *public_article_conditions(datetime.now(UTC)),
            or_(Language.code == "vi", (Language.code == "en") & ~untranslated()),
        )
    )


async def sync_article_chunks(db: AsyncSession) -> int:
    """Đưa chỉ mục về đúng các bài đang công khai. Trả về số bản dịch đã xử lý.

    Mỗi bản dịch là một giao dịch riêng nên một bài lỗi không chặn các bài khác.
    """
    removed = await db.execute(
        delete(ArticleChunk)
        .where(ArticleChunk.translation_id.not_in(_wanted(ArticleTranslation.id)))
        .returning(ArticleChunk.translation_id)
    )
    done = len(set(removed.scalars()))
    await db.commit()

    changed = await db.execute(
        _wanted(ArticleTranslation.id)
        .outerjoin(ArticleChunk, (ArticleChunk.translation_id == ArticleTranslation.id) & (ArticleChunk.position == 0))
        .where(ArticleChunk.source_hash.is_distinct_from(SOURCE_HASH))
        .order_by(Article.publish_at, ArticleTranslation.id)
    )
    for translation_id in list(changed.scalars()):
        try:
            await _index(db, translation_id)
            await db.commit()
            done += 1
        except Exception as exc:
            await db.rollback()
            logger.warning(f"Chatbot could not index article translation {translation_id}: {exc!r}")
    return done


async def _index(db: AsyncSession, translation_id: uuid.UUID) -> None:
    # Đọc nội dung và mã băm trong cùng một câu lệnh: bài bị sửa ngay sau đó sẽ được xử lý ở lần sau.
    # Xét lại điều kiện công khai vì bài có thể vừa bị gỡ trong lúc các bài trước được xử lý.
    row = (
        await db.execute(
            _wanted(
                ArticleTranslation.title, ArticleTranslation.excerpt, ArticleTranslation.content, SOURCE_HASH
            ).where(ArticleTranslation.id == translation_id)
        )
    ).one_or_none()
    await db.execute(delete(ArticleChunk).where(ArticleChunk.translation_id == translation_id))
    if row is None:
        return
    title, excerpt, content, source_hash = row
    # Bài dài mất tới gần một giây; chạy ở luồng khác để không chặn các yêu cầu đang phục vụ.
    pieces = await asyncio.to_thread(split_article, content, excerpt)
    await db.execute(
        insert(ArticleChunk).values(search_vector=func.to_tsvector(_SIMPLE, bindparam("words"))),
        [
            {
                "translation_id": translation_id,
                "position": position,
                "content": chunk,
                "source_hash": source_hash,
                "words": " ".join(search_words(f"{title} {chunk}")),
            }
            for position, chunk in enumerate(pieces)
        ],
    )
