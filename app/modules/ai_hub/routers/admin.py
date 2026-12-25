import time
import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import AppException
from app.modules.ai_hub import config_service
from app.modules.ai_hub.routers.config import config_router
from app.modules.ai_hub.schemas import (
    AIEmbeddingPlaygroundRequest,
    AIEmbeddingPlaygroundResponse,
    AILogItem,
    AILogListResponse,
    AIPlaygroundRequest,
    AIPlaygroundResponse,
    AISettingsResponse,
    AISpendResponse,
)
from app.modules.ai_hub.schemas.admin import (
    LogStatus,
    LogTask,
    ModelType,
    SpendPeriod,
)
from app.modules.ai_hub.service import ai_hub_service
from app.modules.auth.dependencies import require_admin
from app.modules.auth.schemas import UserResponse
from app.shared.ai import AIService, get_ai_service
from app.shared.ai.errors import AICallError
from app.shared.ai.targets import resolve_target

ai_hub_router = APIRouter(dependencies=[Depends(require_admin)])
ai_hub_router.include_router(config_router)


def _provider_error(error: AICallError) -> AppException:
    status_code = 503 if error.kind == "network" else 502
    return AppException(status_code, "AI_PROVIDER_ERROR", error.message)


@ai_hub_router.get("/models", response_model=AISettingsResponse)
async def get_ai_models(
    db: AsyncSession = Depends(get_db),
    ai_service: AIService = Depends(get_ai_service),
) -> AISettingsResponse:
    """Các kết nối, mô hình của cổng mặc định và mô hình có trong nhật ký."""
    raw_models = await ai_service.list_models()
    chat_models = [m for m in raw_models if "embed" not in m["id"].lower()]
    embedding_models = [m for m in raw_models if "embed" in m["id"].lower()]
    return AISettingsResponse(
        active_model=(await resolve_target("translation")).model,
        active_embedding_model=settings.AI_EMBEDDING_MODEL,
        chat_models=chat_models,
        embedding_models=embedding_models,
        embedding_priority_list=["embedding-model (Google gemini-embedding-2)"],
        connections=await ai_hub_service.get_connection_options(
            db, [m["id"] for m in chat_models]
        ),
        log_models=await ai_hub_service.get_log_models(db),
    )


@ai_hub_router.get("/logs", response_model=AILogListResponse)
async def get_ai_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    model: str | None = Query(None),
    status_filter: LogStatus | None = Query(None, alias="status"),
    user_id: uuid.UUID | None = Query(None),
    system_only: bool = Query(False, description="Chỉ cuộc gọi không gắn tài khoản"),
    model_type: ModelType | None = Query(None),
    task: LogTask | None = Query(None),
    db: AsyncSession = Depends(get_db),
) -> AILogListResponse:
    """Nhật ký cuộc gọi AI, mới nhất trước."""
    total, items = await ai_hub_service.get_logs(
        db,
        page=page,
        page_size=page_size,
        model=model,
        status_filter=status_filter,
        user_id=user_id,
        system_only=system_only,
        model_type=model_type,
        task=task,
    )
    return AILogListResponse(
        total=total,
        page=page,
        page_size=page_size,
        items=[AILogItem.model_validate(item) for item in items],
    )


@ai_hub_router.get("/spend", response_model=AISpendResponse)
async def get_ai_spend(
    period: SpendPeriod = Query("day"),
    model_type: ModelType | None = Query(None),
    task: LogTask | None = Query(None),
    db: AsyncSession = Depends(get_db),
) -> AISpendResponse:
    """Thống kê chi phí theo thời gian, người dùng, loại việc và mô hình."""
    return await ai_hub_service.get_spend_statistics(
        db, period=period, model_type=model_type, task=task
    )


@ai_hub_router.post("/playground", response_model=AIPlaygroundResponse)
async def call_ai_playground(
    payload: AIPlaygroundRequest,
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = Depends(require_admin),
    ai_service: AIService = Depends(get_ai_service),
) -> AIPlaygroundResponse:
    """Gọi thử một mô hình qua kết nối đã chọn."""
    target = await config_service.saved_target(db, payload.connection_id, payload.model)
    started = time.monotonic()
    response_meta: dict[str, str] = {}
    try:
        response = await ai_service.generate_text(
            prompt=payload.prompt,
            system_instruction=payload.system_prompt,
            temperature=payload.temperature,
            max_tokens=payload.max_tokens,
            task="playground",
            target=target,
            user_id=current_user.id,
            username=current_user.username,
            response_meta=response_meta,
        )
    except AICallError as exc:
        raise _provider_error(exc) from None
    return AIPlaygroundResponse(
        response=response,
        latency_ms=int((time.monotonic() - started) * 1000),
        actual_model=response_meta.get("actual_model", payload.model),
    )


@ai_hub_router.post(
    "/embedding-playground", response_model=AIEmbeddingPlaygroundResponse
)
async def call_ai_embedding_playground(
    payload: AIEmbeddingPlaygroundRequest,
    current_user: UserResponse = Depends(require_admin),
    ai_service: AIService = Depends(get_ai_service),
) -> AIEmbeddingPlaygroundResponse:
    """Tạo thử vector qua cổng mặc định."""
    started = time.monotonic()
    response_meta: dict[str, str] = {}
    try:
        embedding = await ai_service.generate_embedding(
            text=payload.input,
            model=payload.model,
            user_id=current_user.id,
            username=current_user.username,
            response_meta=response_meta,
        )
    except AICallError as exc:
        raise _provider_error(exc) from None
    return AIEmbeddingPlaygroundResponse(
        embedding=embedding,
        dimensions=len(embedding),
        latency_ms=int((time.monotonic() - started) * 1000),
        actual_model=response_meta.get("actual_model", payload.model),
    )
