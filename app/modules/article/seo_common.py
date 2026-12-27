"""Phần dùng chung của trợ lý SEO bài viết và SEO khoa/bộ môn."""

import json
import re
from types import SimpleNamespace
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.category.models import Category, CategoryTranslation
from app.modules.chatbot.knowledge import department_url, page_url
from app.modules.department.models import Department, DepartmentTranslation
from app.modules.language.models import Language
from app.modules.staff.models import Staff
from app.modules.tag.models import Tag, TagTranslation
from app.shared.ai.errors import MESSAGES, AICallError

_MAX_TARGETS = 15


class SEOAssistantException(AppException):
    """AI không trả được kết quả dùng được. Nội dung của người soạn không bị thay đổi.

    Dùng 503 vì máy chủ trung gian có thể thay phản hồi 502/504 bằng trang lỗi riêng.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(
            status_code=503,
            error_code="SEO_ASSISTANT_FAILED",
            message=f"Trợ lý AI chưa thực hiện được: {reason} "
            "Nội dung của bạn được giữ nguyên, vui lòng thử lại sau.",
        )


def failure_reason(error: Exception) -> str:
    """Lý do an toàn để hiển thị; chi tiết kỹ thuật chỉ nằm trong nhật ký."""
    if isinstance(error, AICallError):
        return error.message
    return MESSAGES["invalid_response"]


def parse_json_object(answer: str) -> dict[str, Any]:
    text = answer.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\n", "", text)
        text = re.sub(r"\n```$", "", text).strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("AI response is not a JSON object")
    return data


def full_url(path: str) -> str:
    return settings.PUBLIC_SITE_URL.rstrip("/") + path


def unit_url(name: str, slug: str, unit_type: str | None, lang: str) -> str:
    return department_url(SimpleNamespace(name=name, slug=slug, unit_type=unit_type), lang)


def _backup_targets(lang: str) -> list[dict[str, str]]:
    pages = (
        [
            ("Home", "/en"),
            ("Admissions Consultation", "/en/admissions-consultation"),
            ("Academics", "/en/academics"),
            ("Faculties", "/en/about/faculties"),
        ]
        if lang == "en"
        else [
            ("Trang chủ", "/vi"),
            ("Tư vấn tuyển sinh", "/vi/tu-van-tuyen-sinh"),
            ("Đào tạo", "/vi/dao-tao"),
            ("Các khoa đào tạo", "/vi/gioi-thieu/cac-khoa-dao-tao"),
        ]
    )
    return [{"name": name, "url": url, "type": "Trang chính"} for name, url in pages]


async def internal_link_targets(
    db: AsyncSession, lang: str, *, include_tags: bool
) -> list[dict[str, str]]:
    """Các trang công khai để AI gợi ý liên kết nội bộ, chỉ gồm mục đang hiển thị."""
    targets: list[dict[str, str]] = []

    def add(name: str, url: str, kind: str) -> None:
        targets.append({"name": name, "url": url, "type": kind})

    try:
        language_id = (
            await db.execute(
                select(Language.id).where(Language.code == lang, Language.is_active.is_(True))
            )
        ).scalar_one_or_none()
        if not language_id:
            # Slug lấy theo ngôn ngữ nào thì đường dẫn phải theo ngôn ngữ đó.
            default = (
                await db.execute(
                    select(Language.id, Language.code).where(Language.is_default.is_(True))
                )
            ).first()
            if default:
                language_id, lang = default

        if language_id:
            categories = await db.execute(
                select(CategoryTranslation.name, CategoryTranslation.slug)
                .join(Category, Category.id == CategoryTranslation.category_id)
                .where(
                    CategoryTranslation.language_id == language_id,
                    Category.deleted_at.is_(None),
                    Category.is_visible.is_(True),
                    Category.status != "INACTIVE",
                )
                .limit(_MAX_TARGETS)
            )
            for name, slug in categories.all():
                add(name, page_url("category", slug, lang), "Danh mục bài viết")

            if include_tags:
                tags = await db.execute(
                    select(TagTranslation.name, TagTranslation.slug)
                    .join(Tag, Tag.id == TagTranslation.tag_id)
                    .where(
                        TagTranslation.language_id == language_id,
                        Tag.deleted_at.is_(None),
                        Tag.is_active.is_(True),
                    )
                    .limit(_MAX_TARGETS)
                )
                for name, slug in tags.all():
                    add(name, page_url("tag", slug, lang), "Thẻ bài viết")

            departments = await db.execute(
                select(
                    DepartmentTranslation.name,
                    DepartmentTranslation.slug,
                    Department.unit_type,
                )
                .join(Department, Department.id == DepartmentTranslation.department_id)
                .where(
                    DepartmentTranslation.language_id == language_id,
                    Department.deleted_at.is_(None),
                    Department.is_active.is_(True),
                )
                .limit(_MAX_TARGETS)
            )
            for name, slug, unit_type in departments.all():
                add(name, unit_url(name, slug, unit_type, lang), "Bộ môn / Khoa")

        staffs = await db.execute(
            select(Staff.full_name, Staff.slug)
            .where(
                Staff.is_active.is_(True),
                Staff.is_visible.is_(True),
                Staff.deleted_at.is_(None),
            )
            .limit(_MAX_TARGETS)
        )
        for name, slug in staffs.all():
            add(name, page_url("staff", slug, lang), "Cán bộ / Giảng viên")
    except Exception as e:
        logger.error(f"Error fetching internal link targets: {e}")
        return _backup_targets(lang)
    return targets
