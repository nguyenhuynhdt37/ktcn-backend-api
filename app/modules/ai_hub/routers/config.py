"""API cấu hình AI, chỉ dành cho superadmin."""

import time
import uuid

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException
from app.modules.ai_hub import config_service
from app.modules.ai_hub.schemas.config import (
    AIConfigResponse,
    ConfigurableTask,
    ConnectionCreate,
    ConnectionDraft,
    ConnectionDraftTest,
    ConnectionModels,
    ConnectionResponse,
    ConnectionTestRequest,
    ConnectionTestResult,
    ConnectionUpdate,
    ModelPriceResponse,
    ModelPriceUpdate,
    TaskSettingUpdate,
)
from app.modules.auth.dependencies import require_super_admin
from app.modules.auth.schemas import UserResponse
from app.shared.ai import AIService, client, get_ai_service
from app.shared.ai.errors import AICallError
from app.shared.ai.types import AITarget

# Đủ cho mô hình suy luận nghĩ ngắn mà vẫn rẻ.
TEST_MAX_TOKENS = 512

config_router = APIRouter(dependencies=[Depends(require_super_admin)])


async def _test(
    ai: AIService,
    target: AITarget,
    user: UserResponse,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> ConnectionTestResult:
    started = time.monotonic()
    try:
        text = await ai.generate_text(
            "Trả lời đúng một từ: OK",
            temperature=temperature,
            max_tokens=max_tokens or TEST_MAX_TOKENS,
            task="connection_test",
            target=target,
            user_id=user.id,
            username=user.username,
        )
        ok, message = True, "Kết nối tốt."
        if not text.strip():
            message = (
                "Kết nối được nhưng mô hình trả về nội dung rỗng. "
                "Mô hình suy luận có thể cần giới hạn token cao hơn."
            )
    except AICallError as exc:
        ok, message = False, exc.message
    return ConnectionTestResult(
        ok=ok, message=message, latency_ms=int((time.monotonic() - started) * 1000)
    )


async def _models(target: AITarget) -> ConnectionModels:
    try:
        return ConnectionModels(models=await client.list_models(target))
    except AICallError as exc:
        raise AppException(502, "AI_PROVIDER_ERROR", exc.message) from None


@config_router.get("/config", response_model=AIConfigResponse)
async def get_config(db: AsyncSession = Depends(get_db)) -> AIConfigResponse:
    return await config_service.get_config(db)


@config_router.post(
    "/connections",
    response_model=ConnectionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_connection(
    payload: ConnectionCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: UserResponse = Depends(require_super_admin),
) -> ConnectionResponse:
    return await config_service.create_connection(db, payload, user, request)


@config_router.post("/connections/test", response_model=ConnectionTestResult)
async def test_unsaved_connection(
    payload: ConnectionDraftTest,
    user: UserResponse = Depends(require_super_admin),
    ai: AIService = Depends(get_ai_service),
) -> ConnectionTestResult:
    """Gọi thử bằng thông tin vừa nhập; tốn một lượng token nhỏ."""
    try:
        target = await config_service.draft_target(payload, payload.model)
    except AppException as exc:
        return ConnectionTestResult(ok=False, message=exc.message, latency_ms=0)
    return await _test(ai, target, user)


@config_router.post("/connections/models", response_model=ConnectionModels)
async def list_unsaved_connection_models(payload: ConnectionDraft) -> ConnectionModels:
    return await _models(await config_service.draft_target(payload, ""))


@config_router.patch("/connections/{connection_id}", response_model=ConnectionResponse)
async def update_connection(
    connection_id: uuid.UUID,
    payload: ConnectionUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: UserResponse = Depends(require_super_admin),
) -> ConnectionResponse:
    return await config_service.update_connection(
        db, connection_id, payload, user, request
    )


@config_router.delete(
    "/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_connection(
    connection_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: UserResponse = Depends(require_super_admin),
) -> None:
    await config_service.delete_connection(db, connection_id, user, request)


@config_router.post(
    "/connections/{connection_id}/test", response_model=ConnectionTestResult
)
async def test_connection(
    connection_id: uuid.UUID,
    payload: ConnectionTestRequest,
    db: AsyncSession = Depends(get_db),
    user: UserResponse = Depends(require_super_admin),
    ai: AIService = Depends(get_ai_service),
) -> ConnectionTestResult:
    """Gọi thử kết nối đã lưu và ghi lại kết quả; tốn một lượng token nhỏ."""
    target = await config_service.saved_target(db, connection_id, payload.model)
    result = await _test(ai, target, user)
    await config_service.save_test_result(db, connection_id, result.ok, result.message)
    return result


@config_router.get(
    "/connections/{connection_id}/models", response_model=ConnectionModels
)
async def list_connection_models(
    connection_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> ConnectionModels:
    return await _models(await config_service.saved_target(db, connection_id, ""))


@config_router.put("/tasks/{task}", response_model=AIConfigResponse)
async def save_task(
    task: ConfigurableTask,
    payload: TaskSettingUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: UserResponse = Depends(require_super_admin),
) -> AIConfigResponse:
    await config_service.save_task(db, task, payload, user, request)
    return await config_service.get_config(db)


@config_router.post("/tasks/{task}/test", response_model=ConnectionTestResult)
async def test_task(
    task: ConfigurableTask,
    payload: TaskSettingUpdate,
    db: AsyncSession = Depends(get_db),
    user: UserResponse = Depends(require_super_admin),
    ai: AIService = Depends(get_ai_service),
) -> ConnectionTestResult:
    """Gọi thử đúng mô hình và tham số đang chọn, ghi lại kết quả cho kết nối."""
    target = await config_service.saved_target(db, payload.connection_id, payload.model)
    result = await _test(
        ai, target, user, payload.temperature, payload.max_output_tokens
    )
    if payload.connection_id:
        await config_service.save_test_result(
            db, payload.connection_id, result.ok, result.message
        )
    return result


@config_router.delete("/tasks/{task}", response_model=AIConfigResponse)
async def reset_task(
    task: ConfigurableTask,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: UserResponse = Depends(require_super_admin),
) -> AIConfigResponse:
    """Quay về cổng và mô hình mặc định trong .env."""
    await config_service.reset_task(db, task, user, request)
    return await config_service.get_config(db)


@config_router.get("/prices", response_model=list[ModelPriceResponse])
async def list_prices(db: AsyncSession = Depends(get_db)) -> list[ModelPriceResponse]:
    return await config_service.list_prices(db)


@config_router.put("/prices", response_model=list[ModelPriceResponse])
async def save_price(
    payload: ModelPriceUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: UserResponse = Depends(require_super_admin),
) -> list[ModelPriceResponse]:
    await config_service.save_price(db, payload, user, request)
    return await config_service.list_prices(db)
