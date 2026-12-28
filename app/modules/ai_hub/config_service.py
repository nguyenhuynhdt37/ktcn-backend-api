"""Quản lý kết nối AI, phân công theo việc và đơn giá (chỉ superadmin)."""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from sqlalchemy import delete, desc, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    AppException,
    BadRequestException,
    ConflictException,
    NotFoundException,
)
from app.modules.ai_hub.models import (
    AIConnection,
    AIModelPrice,
    AIRequestLog,
    AITaskSetting,
)
from app.modules.ai_hub.schemas.config import (
    AIConfigResponse,
    ConnectionCreate,
    ConnectionDraft,
    ConnectionResponse,
    ConnectionUpdate,
    ModelPriceResponse,
    ModelPriceUpdate,
    ProviderPresetResponse,
    TaskSettingResponse,
    TaskSettingUpdate,
)
from app.modules.audit.service import log_action
from app.modules.auth.schemas import UserResponse
from app.shared.ai import credentials, url_guard
from app.shared.ai.errors import AICallError
from app.shared.ai.presets import CUSTOM_PROVIDER, ENV_SCOPE, PRESETS
from app.shared.ai.targets import (
    CONFIGURABLE_TASKS,
    ENV_CONNECTION_NAME,
    connection_target,
    env_model,
    env_target,
    price_scope,
)
from app.shared.ai.types import AITarget


def _bad_request(error: AICallError) -> BadRequestException:
    return BadRequestException(message=error.message, error_code="AI_CONFIG_INVALID")


async def _endpoint(
    provider: str, base_url: str | None, api_style: str, token_param: str
) -> dict[str, str]:
    """Địa chỉ và kiểu API: lấy từ mẫu, hoặc kiểm tra địa chỉ tự nhập."""
    if provider != CUSTOM_PROVIDER:
        preset = PRESETS.get(provider)
        if preset is None:
            raise BadRequestException(message="Nhà cung cấp không được hỗ trợ")
        return {
            "provider": provider,
            "base_url": preset.base_url,
            "api_style": preset.api_style,
            "token_param": preset.token_param,
        }
    try:
        url = url_guard.normalize_base_url(base_url or "")
        await url_guard.resolve_public(url.split("/")[2])
    except AICallError as exc:
        raise _bad_request(exc) from None
    return {
        "provider": provider,
        "base_url": url,
        "api_style": api_style,
        "token_param": token_param,
    }


def _encrypted_key(api_key: str) -> dict[str, str | None]:
    try:
        encrypted = credentials.encrypt_api_key(api_key)
    except AICallError as exc:
        raise AppException(503, "AI_CREDENTIALS_KEY_MISSING", exc.message) from None
    return {
        "api_key_encrypted": encrypted,
        "api_key_last4": credentials.key_suffix(api_key),
    }


async def _get(
    db: AsyncSession, connection_id: uuid.UUID, *, lock: bool = False
) -> AIConnection:
    query = select(AIConnection).where(AIConnection.id == connection_id)
    if lock:
        query = query.with_for_update()
    connection: AIConnection | None = await db.scalar(query)
    if connection is None:
        raise NotFoundException(message="Không tìm thấy kết nối AI")
    return connection


async def _tasks_using(db: AsyncSession, connection_id: uuid.UUID) -> list[str]:
    rows = await db.scalars(
        select(AITaskSetting.task).where(AITaskSetting.connection_id == connection_id)
    )
    return sorted(CONFIGURABLE_TASKS.get(task, task) for task in rows)


async def _ensure_unused(db: AsyncSession, connection: AIConnection) -> None:
    tasks = await _tasks_using(db, connection.id)
    if tasks:
        raise ConflictException(
            message=f"Kết nối đang dùng cho: {', '.join(tasks)}. "
            "Hãy chuyển sang kết nối khác trước."
        )


async def _commit(db: AsyncSession, conflict_message: str) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise ConflictException(message=conflict_message) from None


async def _ensure_name_free(
    db: AsyncSession, name: str, own_id: uuid.UUID | None = None
) -> None:
    query = select(AIConnection.id).where(AIConnection.name == name)
    if own_id:
        query = query.where(AIConnection.id != own_id)
    if name == ENV_CONNECTION_NAME or await db.scalar(query):
        raise ConflictException(message=_NAME_TAKEN)


_NAME_TAKEN = "Tên kết nối đã được dùng."
_RETRY = "Thiết lập vừa được người khác thay đổi. Hãy tải lại trang."


def _connection_response(
    connection: AIConnection, used_by: list[str]
) -> ConnectionResponse:
    token = connection.api_key_encrypted
    return ConnectionResponse(
        id=connection.id,
        name=connection.name,
        provider=connection.provider,
        api_style=connection.api_style,
        base_url=connection.base_url,
        token_param=connection.token_param,
        has_key=token is not None,
        api_key_last4=connection.api_key_last4,
        needs_new_key=token is not None and not credentials.can_decrypt(token),
        is_enabled=connection.is_enabled,
        last_test_at=connection.last_test_at,
        last_test_ok=connection.last_test_ok,
        last_test_message=connection.last_test_message,
        used_by=used_by,
    )


async def get_config(db: AsyncSession) -> AIConfigResponse:
    connections = list(
        await db.scalars(select(AIConnection).order_by(AIConnection.created_at))
    )
    saved = {row.task: row for row in await db.scalars(select(AITaskSetting))}
    by_id = {connection.id: connection for connection in connections}

    tasks = []
    for task, label in CONFIGURABLE_TASKS.items():
        row = saved.get(task)
        connection = by_id.get(row.connection_id) if row and row.connection_id else None
        # Bỏ qua kết quả của thiết lập cũ.
        changes = [item.updated_at for item in (row, connection) if item]
        query = select(AIRequestLog).where(AIRequestLog.task == task)
        if changes:
            query = query.where(AIRequestLog.created_at > max(changes))
        last = await db.scalar(query.order_by(desc(AIRequestLog.created_at)).limit(1))
        ok = last.status == "SUCCESS" if last else None
        tasks.append(
            TaskSettingResponse(
                task=task,
                label=label,
                configured=row is not None,
                connection_id=row.connection_id if row else None,
                model=row.model if row else env_model(task),
                temperature=row.temperature if row else None,
                max_output_tokens=row.max_output_tokens if row else None,
                env_model=env_model(task),
                last_call_at=last.created_at if last else None,
                last_call_ok=ok,
                last_call_message=last.error_message if last and not ok else None,
            )
        )

    return AIConfigResponse(
        can_store_keys=credentials.is_configured(),
        env_has_key=bool(settings.AI_API_KEY),
        presets=[ProviderPresetResponse.model_validate(p) for p in PRESETS.values()],
        connections=[
            _connection_response(
                connection,
                [t for t, row in saved.items() if row.connection_id == connection.id],
            )
            for connection in connections
        ],
        tasks=tasks,
    )


async def create_connection(
    db: AsyncSession, payload: ConnectionCreate, user: UserResponse, request: Request
) -> ConnectionResponse:
    await _ensure_name_free(db, payload.name)
    api_key = payload.api_key.get_secret_value() if payload.api_key else ""
    if not api_key and payload.provider != CUSTOM_PROVIDER:
        raise BadRequestException(message="Hãy nhập khóa API")
    endpoint = await _endpoint(
        payload.provider, payload.base_url, payload.api_style, payload.token_param
    )
    connection = AIConnection(
        name=payload.name,
        is_enabled=payload.is_enabled,
        created_by=user.id,
        updated_by=user.id,
        **endpoint,
        **(_encrypted_key(api_key) if api_key else {}),
    )
    db.add(connection)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise ConflictException(message=_NAME_TAKEN) from None
    await log_action(
        db,
        user,
        "AI_CONNECTION_CREATED",
        "ai",
        connection.id,
        {"name": connection.name, "provider": connection.provider},
        request,
    )
    await _commit(db, _NAME_TAKEN)
    await db.refresh(connection)
    return _connection_response(connection, [])


async def _changed_fields(
    db: AsyncSession, connection: AIConnection, payload: ConnectionUpdate
) -> dict[str, Any]:
    """Các trường thực sự đổi so với dữ liệu mới nhất; dòng được khóa để sửa."""
    sent = payload.model_dump(exclude_none=True, exclude={"api_key"})
    changes = {k: v for k, v in sent.items() if k in ("name", "is_enabled")}
    # Chỉ kiểm tra lại địa chỉ khi có đổi, để đổi tên hay tắt được cả khi DNS lỗi.
    if sent.keys() - changes.keys():
        changes |= await _endpoint(
            sent.get("provider", connection.provider),
            sent.get("base_url", connection.base_url),
            sent.get("api_style", connection.api_style),
            sent.get("token_param", connection.token_param),
        )
    # Khóa dòng sau khi phân giải tên miền xong.
    await db.refresh(connection, with_for_update=True)
    return {k: v for k, v in changes.items() if getattr(connection, k) != v}


async def update_connection(
    db: AsyncSession,
    connection_id: uuid.UUID,
    payload: ConnectionUpdate,
    user: UserResponse,
    request: Request,
) -> ConnectionResponse:
    connection = await _get(db, connection_id)
    changes = await _changed_fields(db, connection, payload)
    provider = changes.get("provider", connection.provider)

    api_key = payload.api_key.get_secret_value() if payload.api_key else ""
    moved = changes.keys() & {"provider", "base_url"}
    needs_key = connection.api_key_encrypted or provider != CUSTOM_PROVIDER
    if moved and needs_key and not api_key:
        # Không để khóa cũ bị gửi tới địa chỉ mới.
        raise BadRequestException(
            message="Đổi nhà cung cấp hoặc địa chỉ thì phải nhập lại khóa API"
        )
    if "name" in changes:
        await _ensure_name_free(db, changes["name"], connection.id)
    if changes.get("is_enabled") is False:
        await _ensure_unused(db, connection)

    audit = {k: {"old": getattr(connection, k), "new": v} for k, v in changes.items()}
    if api_key:
        changes |= _encrypted_key(api_key)
    if api_key or moved:
        changes |= {
            "last_test_at": None,
            "last_test_ok": None,
            "last_test_message": None,
        }
    if changes:
        for field, value in changes.items():
            setattr(connection, field, value)
        connection.updated_by = user.id
        await log_action(
            db,
            user,
            "AI_CONNECTION_UPDATED",
            "ai",
            connection.id,
            {"name": connection.name, "changes": audit, "key_changed": bool(api_key)},
            request,
        )
    await _commit(db, _NAME_TAKEN)
    await db.refresh(connection)
    rows = await db.scalars(
        select(AITaskSetting.task).where(AITaskSetting.connection_id == connection.id)
    )
    return _connection_response(connection, list(rows))


async def delete_connection(
    db: AsyncSession, connection_id: uuid.UUID, user: UserResponse, request: Request
) -> None:
    connection = await _get(db, connection_id, lock=True)
    await _ensure_unused(db, connection)
    if connection.provider == CUSTOM_PROVIDER:
        scope = price_scope(connection.provider, connection.id)
        await db.execute(delete(AIModelPrice).where(AIModelPrice.price_scope == scope))
    await log_action(
        db,
        user,
        "AI_CONNECTION_DELETED",
        "ai",
        connection.id,
        {"name": connection.name, "provider": connection.provider},
        request,
    )
    await db.delete(connection)
    await _commit(db, _RETRY)


async def draft_target(payload: ConnectionDraft, model: str) -> AITarget:
    """Đích gọi thử cho kết nối chưa lưu."""
    endpoint = await _endpoint(
        payload.provider, payload.base_url, payload.api_style, payload.token_param
    )
    return AITarget(
        connection_id=None,
        connection_name="Kết nối chưa lưu",
        provider=payload.provider,
        price_scope=payload.provider,
        api_style=endpoint["api_style"],
        base_url=endpoint["base_url"],
        token_param=endpoint["token_param"],
        api_key=payload.api_key.get_secret_value() if payload.api_key else "",
        model=model,
    )


async def saved_target(
    db: AsyncSession, connection_id: uuid.UUID | None, model: str
) -> AITarget:
    """Đích của kết nối đã lưu; None là cổng mặc định."""
    if connection_id is None:
        return env_target(model)
    target = connection_target(await _get(db, connection_id), model)
    # Trả kết nối database trước khi chờ nhà cung cấp trả lời.
    await db.rollback()
    return target


async def save_test_result(
    db: AsyncSession, connection_id: uuid.UUID, ok: bool, message: str
) -> None:
    await db.execute(
        update(AIConnection)
        .where(AIConnection.id == connection_id)
        .values(
            last_test_at=datetime.now(UTC),
            last_test_ok=ok,
            last_test_message=message[:500],
            # Gọi thử không phải là đổi thiết lập: giữ nguyên để cảnh báo lỗi của
            # chatbot và dịch bài không bị ẩn.
            updated_at=AIConnection.updated_at,
        )
    )
    await db.commit()


async def save_task(
    db: AsyncSession,
    task: str,
    payload: TaskSettingUpdate,
    user: UserResponse,
    request: Request,
) -> None:
    connection_name = ENV_CONNECTION_NAME
    if payload.connection_id:
        connection = await _get(db, payload.connection_id, lock=True)
        if not connection.is_enabled:
            raise ConflictException(message="Kết nối này đang tắt")
        connection_name = connection.name
    row = await db.scalar(
        select(AITaskSetting).where(AITaskSetting.task == task).with_for_update()
    )
    if row is None:
        row = AITaskSetting(task=task)
        db.add(row)
    for field, value in payload.model_dump().items():
        setattr(row, field, value)
    row.updated_by = user.id
    await log_action(
        db,
        user,
        "AI_TASK_UPDATED",
        "ai",
        payload.connection_id,
        {"task": task, "connection": connection_name, **payload.model_dump()},
        request,
    )
    await _commit(db, _RETRY)


async def reset_task(
    db: AsyncSession, task: str, user: UserResponse, request: Request
) -> None:
    await db.execute(delete(AITaskSetting).where(AITaskSetting.task == task))
    await log_action(db, user, "AI_TASK_RESET", "ai", None, {"task": task}, request)
    await db.commit()


async def _scope_labels(db: AsyncSession) -> dict[str, str]:
    labels = {ENV_SCOPE: ENV_CONNECTION_NAME}
    labels |= {code: preset.label for code, preset in PRESETS.items()}
    custom = await db.execute(
        select(AIConnection.id, AIConnection.name).where(
            AIConnection.provider == CUSTOM_PROVIDER
        )
    )
    labels |= {price_scope(CUSTOM_PROVIDER, row.id): row.name for row in custom}
    return labels


async def list_prices(db: AsyncSession) -> list[ModelPriceResponse]:
    """Đơn giá đã nhập, cùng các mô hình đang chọn hoặc đã gọi mà chưa có giá."""
    labels = await _scope_labels(db)
    prices = {
        (p.price_scope, p.model): p for p in await db.scalars(select(AIModelPrice))
    }
    unpriced = dict.fromkeys(prices, 0)

    chosen = await db.execute(
        select(
            AITaskSetting.connection_id, AIConnection.provider, AITaskSetting.model
        ).outerjoin(AIConnection, AITaskSetting.connection_id == AIConnection.id)
    )
    for connection_id, provider, model in chosen:
        scope = price_scope(provider, connection_id) if connection_id else ENV_SCOPE
        unpriced.setdefault((scope, model), 0)

    used = await db.execute(
        select(
            AIRequestLog.connection_id,
            AIConnection.provider,
            AIRequestLog.model,
            func.count().filter(AIRequestLog.cost_source == "none").label("missing"),
        )
        .outerjoin(AIConnection, AIRequestLog.connection_id == AIConnection.id)
        .where(
            AIRequestLog.cost_source.in_(["none", "price_table"]),
            # Bỏ qua kết nối đã xóa: không còn biết đơn giá thuộc về đâu.
            (AIRequestLog.connection_id.is_not(None))
            | (AIRequestLog.connection_name == ENV_CONNECTION_NAME),
        )
        .group_by(
            AIRequestLog.connection_id, AIConnection.provider, AIRequestLog.model
        )
    )
    for connection_id, provider, model, missing in used:
        scope = price_scope(provider, connection_id) if connection_id else ENV_SCOPE
        unpriced[(scope, model)] = unpriced.get((scope, model), 0) + missing

    items = []
    for (scope, model), missing in unpriced.items():
        price = prices.get((scope, model))
        items.append(
            ModelPriceResponse(
                price_scope=scope,
                scope_label=labels.get(scope, scope),
                model=model,
                has_price=price is not None,
                input_per_1m=float(price.input_per_1m) if price else None,
                output_per_1m=float(price.output_per_1m) if price else None,
                unpriced_calls=missing,
            )
        )
    return sorted(items, key=lambda i: (i.has_price, i.scope_label, i.model))


async def save_price(
    db: AsyncSession, payload: ModelPriceUpdate, user: UserResponse, request: Request
) -> None:
    if payload.price_scope not in await _scope_labels(db):
        raise BadRequestException(message="Không tìm thấy nhà cung cấp của đơn giá này")
    if payload.input_per_1m is None:
        await db.execute(
            delete(AIModelPrice).where(
                AIModelPrice.price_scope == payload.price_scope,
                AIModelPrice.model == payload.model,
            )
        )
    else:
        values = {
            "input_per_1m": payload.input_per_1m,
            "output_per_1m": payload.output_per_1m,
            "updated_by": user.id,
        }
        await db.execute(
            insert(AIModelPrice)
            .values(price_scope=payload.price_scope, model=payload.model, **values)
            .on_conflict_do_update(
                constraint="uq_ai_model_prices_scope_model",
                set_={**values, "updated_at": datetime.now(UTC)},
            )
        )
    await log_action(
        db,
        user,
        "AI_PRICE_UPDATED",
        "ai",
        None,
        payload.model_dump(mode="json"),
        request,
    )
    await db.commit()
