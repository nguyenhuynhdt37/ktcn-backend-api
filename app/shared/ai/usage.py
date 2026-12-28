"""Ghi nhật ký cuộc gọi AI kèm chi phí."""

import uuid
from decimal import Decimal

from loguru import logger
from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionLocal
from app.modules.ai_hub.models import AIModelPrice, AIRequestLog
from app.shared.ai.errors import AICallError
from app.shared.ai.types import AIResult, AITarget

_PER_MILLION = Decimal(1_000_000)


async def _cost(
    session: AsyncSession, target: AITarget, result: AIResult
) -> tuple[float, str]:
    if result.provider_cost is not None:
        return result.provider_cost, "provider"
    price = await session.scalar(
        select(AIModelPrice)
        .where(
            AIModelPrice.price_scope == target.price_scope,
            AIModelPrice.model.in_([result.model, target.model]),
        )
        # Ưu tiên giá của mô hình thật đã trả lời.
        .order_by(case((AIModelPrice.model == result.model, 0), else_=1))
        .limit(1)
    )
    if price is None:
        return 0.0, "none"
    total = (
        result.tokens_prompt * price.input_per_1m
        + result.tokens_completion * price.output_per_1m
    )
    return float(total / _PER_MILLION), "price_table"


async def save_call(
    target: AITarget,
    *,
    task: str,
    prompt: str,
    latency_ms: int,
    result: AIResult | None = None,
    error: AICallError | None = None,
    user_id: uuid.UUID | None = None,
    username: str | None = None,
) -> None:
    """Lưu bằng session riêng để không commit giao dịch của nơi gọi."""
    try:
        async with SessionLocal() as session:
            cost, cost_source = 0.0, None
            if result is not None:
                cost, cost_source = await _cost(session, target, result)
            session.add(
                AIRequestLog(
                    user_id=user_id,
                    username=username,
                    task=task,
                    connection_id=target.connection_id,
                    connection_name=target.connection_name,
                    requested_model=target.model[:100],
                    model=(result.model if result else target.model)[:100],
                    prompt=prompt.replace("\x00", ""),
                    response=result.text if result else None,
                    tokens_prompt=result.tokens_prompt if result else 0,
                    tokens_completion=result.tokens_completion if result else 0,
                    cost=cost,
                    cost_source=cost_source,
                    latency_ms=latency_ms,
                    status="FAILED" if error else "SUCCESS",
                    error_message=error.log_text[:1000] if error else None,
                )
            )
            await session.commit()
    except Exception as exc:
        # Lỗi ghi nhật ký không được làm hỏng câu trả lời của AI.
        logger.error(f"Failed to save AI request log: {type(exc).__name__}")
