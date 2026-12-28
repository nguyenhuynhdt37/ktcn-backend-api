"""Thống kê và nhật ký cuộc gọi AI."""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Select, and_, case, desc, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai_hub.models import AIConnection, AIRequestLog, AITaskSetting
from app.modules.ai_hub.schemas.admin import (
    AIConnectionOption,
    AIModelSpendItem,
    AISpendItem,
    AISpendResponse,
    AISpendTotals,
    AITaskSpendItem,
    AIUsage,
    AIUserSpendItem,
)
from app.modules.auth.models import User
from app.shared.ai.targets import ENV_CONNECTION_NAME

TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")
LEGACY_TASK = "legacy"

_FORMATS = {"day": "YYYY-MM-DD", "month": "YYYY-MM", "year": "YYYY", "all": "YYYY"}

_IS_EMBEDDING = or_(
    AIRequestLog.task == "embedding",
    # Dòng cũ chưa ghi loại việc: đoán theo tên mô hình.
    and_(AIRequestLog.task.is_(None), AIRequestLog.model.ilike("%embed%")),
)

_USAGE = (
    func.coalesce(func.sum(AIRequestLog.cost), 0).label("total_cost"),
    func.coalesce(
        func.sum(AIRequestLog.tokens_prompt + AIRequestLog.tokens_completion), 0
    ).label("total_tokens"),
    func.count().label("total_requests"),
)


def _common_filters(model_type: str | None, task: str | None) -> list[Any]:
    filters: list[Any] = []
    if model_type == "embedding":
        filters.append(_IS_EMBEDDING)
    elif model_type == "chat":
        filters.append(not_(func.coalesce(_IS_EMBEDDING, False)))
    if task == LEGACY_TASK:
        filters.append(AIRequestLog.task.is_(None))
    elif task:
        filters.append(AIRequestLog.task == task)
    return filters


def _first_day(period: str, today: date) -> date | None:
    if period == "day":
        return today - timedelta(days=29)
    if period == "month":
        months = today.year * 12 + today.month - 12
        return date(months // 12, months % 12 + 1, 1)
    if period == "year":
        return date(today.year - 4, 1, 1)
    return None


def _labels(period: str, first: date, today: date) -> list[str]:
    if period == "day":
        days = (today - first).days + 1
        return [(first + timedelta(days=i)).isoformat() for i in range(days)]
    if period == "month":
        start = first.year * 12 + first.month - 1
        end = today.year * 12 + today.month - 1
        return [f"{m // 12:04d}-{m % 12 + 1:02d}" for m in range(start, end + 1)]
    return [str(year) for year in range(first.year, today.year + 1)]


def _usage(row: Any) -> dict[str, Any]:
    return {
        "total_cost": float(row.total_cost),
        "total_tokens": int(row.total_tokens),
        "total_requests": int(row.total_requests),
    }


class AIHubService:
    async def get_logs(
        self,
        db: AsyncSession,
        *,
        page: int = 1,
        page_size: int = 10,
        model: str | None = None,
        status_filter: str | None = None,
        user_id: uuid.UUID | None = None,
        system_only: bool = False,
        model_type: str | None = None,
        task: str | None = None,
    ) -> tuple[int, list[AIRequestLog]]:
        filters = _common_filters(model_type, task)
        if model:
            filters.append(AIRequestLog.model == model)
        if status_filter:
            filters.append(AIRequestLog.status == status_filter)
        if system_only:
            filters += [AIRequestLog.user_id.is_(None), AIRequestLog.username.is_(None)]
        elif user_id:
            filters.append(AIRequestLog.user_id == user_id)

        total = await db.scalar(
            select(func.count()).select_from(AIRequestLog).where(*filters)
        )
        items = await db.scalars(
            select(AIRequestLog)
            .where(*filters)
            .order_by(desc(AIRequestLog.created_at), AIRequestLog.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return total or 0, list(items)

    async def get_spend_statistics(
        self,
        db: AsyncSession,
        period: str = "day",
        model_type: str | None = None,
        task: str | None = None,
    ) -> AISpendResponse:
        """Tổng hợp chi phí; mọi khối dùng chung khoảng thời gian và bộ lọc.

        `day`: 30 ngày gần nhất, `month`: 12 tháng, `year`: 5 năm, `all`: toàn bộ.
        """
        today = datetime.now(UTC).astimezone(TIMEZONE).date()
        first = _first_day(period, today)
        filters = _common_filters(model_type, task)
        if first:
            filters.append(
                AIRequestLog.created_at >= datetime.combine(first, time(), TIMEZONE)
            )

        totals = (
            await db.execute(
                select(
                    *_USAGE,
                    func.count()
                    .filter(AIRequestLog.status == "FAILED")
                    .label("failed_requests"),
                    func.count()
                    .filter(AIRequestLog.cost_source == "none")
                    .label("unpriced_requests"),
                    func.count()
                    .filter(AIRequestLog.cost_source == "legacy")
                    .label("legacy_requests"),
                    func.min(AIRequestLog.created_at).label("oldest"),
                ).where(*filters)
            )
        ).one()

        bucket: ColumnElement[str] = func.to_char(
            func.timezone(TIMEZONE.key, AIRequestLog.created_at), _FORMATS[period]
        ).label("label")
        buckets = {
            row.label: _usage(row)
            for row in await db.execute(self._grouped(filters, bucket))
        }
        if first is None:
            oldest = totals.oldest
            first = oldest.astimezone(TIMEZONE).date() if oldest else today
        time_series = [
            AISpendItem(label=label, **buckets.get(label, AIUsage().model_dump()))
            for label in _labels(period, first, today)
        ]

        task_name = func.coalesce(AIRequestLog.task, LEGACY_TASK).label("task")
        model_name = AIRequestLog.model.label("model")
        return AISpendResponse(
            totals=AISpendTotals(
                **_usage(totals),
                failed_requests=totals.failed_requests,
                unpriced_requests=totals.unpriced_requests,
                legacy_requests=totals.legacy_requests,
            ),
            time_series=time_series,
            user_spend=await self._by_user(db, filters),
            task_spend=[
                AITaskSpendItem(task=row.task, **_usage(row))
                for row in await db.execute(self._grouped(filters, task_name))
            ],
            model_spend=[
                AIModelSpendItem(model=row.model, **_usage(row))
                for row in await db.execute(self._grouped(filters, model_name))
            ],
        )

    @staticmethod
    def _grouped(filters: list[Any], key: ColumnElement[Any]) -> Select[Any]:
        return (
            select(key, *_USAGE)
            .where(*filters)
            .group_by(key)
            .order_by(desc("total_cost"), desc("total_requests"))
        )

    @staticmethod
    async def _by_user(db: AsyncSession, filters: list[Any]) -> list[AIUserSpendItem]:
        # Gom theo tài khoản, không theo username, để đổi tên không tách thành hai dòng.
        orphan_name = case((AIRequestLog.user_id.is_(None), AIRequestLog.username))
        usage = (
            select(
                AIRequestLog.user_id,
                orphan_name.label("orphan_name"),
                func.max(AIRequestLog.username).label("logged_name"),
                *_USAGE,
            )
            .where(*filters)
            .group_by(AIRequestLog.user_id, orphan_name)
            .subquery()
        )
        rows = await db.execute(
            select(usage, User.username, User.full_name)
            .outerjoin(User, usage.c.user_id == User.id)
            .order_by(desc(usage.c.total_cost), desc(usage.c.total_requests))
        )
        items = []
        for row in rows:
            if row.user_id:
                full_name = row.full_name
            elif row.orphan_name:
                full_name = "Tài khoản không còn tồn tại"
            else:
                full_name = "Khách và hệ thống"
            items.append(
                AIUserSpendItem(
                    user_id=row.user_id,
                    username=row.username or row.logged_name or "system",
                    full_name=full_name,
                    **_usage(row),
                )
            )
        return items

    async def get_log_models(self, db: AsyncSession) -> list[str]:
        rows = await db.scalars(
            select(AIRequestLog.model).distinct().order_by(AIRequestLog.model)
        )
        return list(rows)

    async def get_connection_options(
        self, db: AsyncSession, gateway_models: list[str]
    ) -> list[AIConnectionOption]:
        connections = await db.execute(
            select(AIConnection.id, AIConnection.name)
            .where(AIConnection.is_enabled)
            .order_by(AIConnection.created_at)
        )
        models: dict[uuid.UUID, set[str]] = {}
        sources: tuple[Select[Any], ...] = (
            select(AITaskSetting.connection_id, AITaskSetting.model),
            select(AIRequestLog.connection_id, AIRequestLog.requested_model)
            .where(AIRequestLog.status == "SUCCESS")
            .distinct(),
        )
        for source in sources:
            for connection_id, model in await db.execute(source):
                if connection_id and model:
                    models.setdefault(connection_id, set()).add(model)
        return [
            AIConnectionOption(
                id=None, name=ENV_CONNECTION_NAME, models=gateway_models
            ),
            *(
                AIConnectionOption(
                    id=row.id, name=row.name, models=sorted(models.get(row.id, ()))
                )
                for row in connections
            ),
        ]


ai_hub_service = AIHubService()
