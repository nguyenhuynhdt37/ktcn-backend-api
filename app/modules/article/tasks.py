from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.database import SessionLocal
from app.core.revalidation import revalidation_service
from app.modules.article.models import Article, ArticleStatus, ArticleTranslation
from app.modules.auth.models import User


def _resolve_task_article_title(article: Article) -> str:
    translations = getattr(article, "translations", None) or []
    for t in translations:
        if getattr(t, "language", None) and t.language.code == "vi" and t.title:
            return t.title
    for t in translations:
        if getattr(t, "title", None):
            return t.title
    return getattr(article, "title", None) or "Chưa dịch"


async def auto_publish_scheduled_articles() -> None:
    """
    Quét và tự động chuyển các bài viết ở trạng thái SCHEDULED sang PUBLISHED
    khi thời điểm publish_at <= hiện tại.
    """
    async with SessionLocal() as db:
        try:
            now = datetime.now(UTC)
            # 1. Tìm các bài viết SCHEDULED đã đến giờ xuất bản
            stmt = (
                select(Article)
                .where(
                    Article.status == ArticleStatus.SCHEDULED,
                    Article.is_draft == False,
                    Article.publish_at <= now,
                    Article.deleted_at == None
                )
                .options(
                    selectinload(Article.translations).selectinload(ArticleTranslation.language)
                )
                # Hai tiến trình chạy cùng lúc thì mỗi bài chỉ được đăng một lần.
                .with_for_update(skip_locked=True)
            )
            res = await db.execute(stmt)
            articles = list(res.scalars().all())

            if not articles:
                return

            # 2. Lấy user hệ thống (chọn tài khoản superadmin làm đại diện cho hệ thống)
            user_stmt = select(User).where(User.username == "superadmin")
            user_res = await db.execute(user_stmt)
            system_user = user_res.scalars().first()

            from app.modules.audit.service import log_action

            # 3. Cập nhật từng bài viết và ghi nhận audit log
            for article in articles:
                previous_status = article.status.value
                article.status = ArticleStatus.PUBLISHED
                article.published_at = now
                article.last_edited_at = now
                db.add(article)

                if system_user:
                    # Ghi nhận audit log hành động tự động xuất bản
                    await log_action(
                        db,
                        system_user,
                        "ARTICLE_AUTO_PUBLISHED",
                        "article",
                        article.id,
                        {
                            "title": _resolve_task_article_title(article),
                            "previous_status": previous_status,
                            "scheduler": True,
                        },
                    )

            await db.commit()
            revalidation_service.schedule()
            logger.info(f"[Scheduler] Đã tự động xuất bản thành công {len(articles)} bài viết lên lịch.")
        except Exception as ex:
            await db.rollback()
            logger.error(f"[Scheduler] Lỗi trong quá trình tự động xuất bản bài viết: {str(ex)}")


async def refresh_site_after_expiry() -> None:
    """Báo website xóa bộ nhớ đệm khi vừa có bài hết hạn, để bài không hiện thêm vài phút."""
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        # Nhìn lại hai phút (tác vụ chạy mỗi phút) để một lần chạy trễ không bỏ sót bài.
        expired = await db.scalar(
            select(Article.id)
            .where(
                Article.status == ArticleStatus.PUBLISHED,
                Article.is_draft.is_(False),
                Article.deleted_at.is_(None),
                Article.expire_at > now - timedelta(minutes=2),
                Article.expire_at <= now,
            )
            .limit(1)
        )
    if expired:
        revalidation_service.schedule()


async def index_articles_for_chatbot() -> None:
    """Cập nhật các đoạn bài viết mà chatbot dùng để tìm kiếm."""
    from app.modules.chatbot.article_index import sync_article_chunks

    async with SessionLocal() as db:
        try:
            changed = await sync_article_chunks(db)
        except Exception as ex:
            await db.rollback()
            logger.error(f"[Scheduler] Lỗi khi lập chỉ mục bài viết cho chatbot: {ex!r}")
            return
    if changed:
        logger.info(f"[Scheduler] Đã lập chỉ mục {changed} bản dịch bài viết cho chatbot.")


def start_chatbot_index_scheduler() -> AsyncIOScheduler:
    """Lập chỉ mục ngay khi khởi động rồi mỗi phút một lần. Nơi gọi phải shutdown() khi ứng dụng dừng."""
    scheduler = AsyncIOScheduler()
    scheduler.add_job(index_articles_for_chatbot, "interval", minutes=1, next_run_time=datetime.now(UTC))
    scheduler.start()
    return scheduler


def start_article_scheduler() -> AsyncIOScheduler:
    """Đăng bài đến hẹn và ẩn bài hết hạn, ngay khi khởi động rồi mỗi phút một lần. Nơi gọi phải shutdown() khi ứng dụng dừng."""
    scheduler = AsyncIOScheduler()
    for job in (auto_publish_scheduled_articles, refresh_site_after_expiry):
        scheduler.add_job(job, "interval", minutes=1, next_run_time=datetime.now(UTC))
    scheduler.start()
    return scheduler
