import asyncio
import json
import uuid

import anyio
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from loguru import logger
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import NotFoundException
from app.modules.auth.dependencies import get_current_user, get_current_user_optional
from app.modules.auth.schemas import UserResponse
from app.modules.notification.schemas import (
    MarkAllReadResponse,
    NotificationPaginationResponse,
    NotificationResponse,
    PushSubscriptionCreate,
    PushSubscriptionUnsubscribe,
    UnreadCountResponse,
)
from app.modules.notification.service import notification_service
from app.shared.redis import get_notification_redis

router = APIRouter()


@router.get("", response_model=NotificationPaginationResponse)
async def list_notifications(
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    unread_only: bool = Query(default=False),
    lang: str | None = Query(default=None),
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NotificationPaginationResponse:
    from app.core.language import get_locale_from_request
    resolved_lang = get_locale_from_request(request, lang)

    items, total, unread_count = await notification_service.list_for_user(
        db,
        recipient_id=current_user.id,
        is_admin=current_user.is_admin,
        page=page,
        page_size=page_size,
        unread_only=unread_only,
        lang=resolved_lang,
    )
    total_pages = (total + page_size - 1) // page_size if total else 0
    return NotificationPaginationResponse(
        items=[NotificationResponse.model_validate(item) for item in items],
        page=page,
        page_size=page_size,
        total_items=total,
        total_pages=total_pages,
        unread_count=unread_count,
        has_next=page < total_pages,
        has_previous=page > 1,
    )


@router.get("/unread-count", response_model=UnreadCountResponse)
async def unread_count(
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UnreadCountResponse:
    _, _, count = await notification_service.list_for_user(
        db,
        recipient_id=current_user.id,
        is_admin=current_user.is_admin,
        page=1,
        page_size=1,
        unread_only=False,
    )
    return UnreadCountResponse(unread_count=count)


@router.patch("/{notification_id}/read", response_model=NotificationResponse)
async def mark_notification_read(
    notification_id: uuid.UUID,
    lang: str = Query(default="vi"),
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NotificationResponse:
    item = await notification_service.mark_read(
        db,
        notification_id=notification_id,
        recipient_id=current_user.id,
        is_admin=current_user.is_admin,
        lang=lang,
    )

    if not item:
        raise NotFoundException(
            message="Không tìm thấy thông báo",
            error_code="NOTIFICATION_NOT_FOUND",
        )
    return NotificationResponse.model_validate(item)


@router.post("/read-all", response_model=MarkAllReadResponse)
async def mark_all_notifications_read(
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MarkAllReadResponse:
    count = await notification_service.mark_all_read(
        db,
        recipient_id=current_user.id,
    )
    return MarkAllReadResponse(updated_count=count)


@router.get("/stream")
async def notification_stream(
    current_user: UserResponse = Depends(get_current_user),
    redis_client: aioredis.Redis = Depends(get_notification_redis),
) -> StreamingResponse:
    async def event_generator():
        pubsub = redis_client.pubsub()
        channel = f"admin-notifications:{current_user.id}"
        try:
            await pubsub.subscribe(channel)
            yield "event: ready\ndata: {}\n\n"
            while True:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=20,
                )
                if message and message.get("data"):
                    data = message["data"]
                    if not isinstance(data, str):
                        data = json.dumps(data)
                    yield f"event: notification\ndata: {data}\n\n"
                else:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(0.1)
        except RedisError as exc:
            # Hẹn trình duyệt 30 giây sau mới nối lại, tránh dồn dập khi Redis lỗi.
            logger.warning("Notification stream stopped: {}", exc)
            yield "retry: 30000\n\n"
        finally:
            # Khi tab đóng, tác vụ này đã bị hủy nên mọi await đều bị ngắt ngay.
            # Phải che lại thì kết nối mới được trả về nhóm.
            with anyio.CancelScope(shield=True):
                await pubsub.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# Portal Router for Web Push Notifications
portal_router = APIRouter()


@portal_router.get("/vapid-public-key")
async def get_vapid_public_key() -> dict:
    from app.core.config import settings
    return {"public_key": settings.VAPID_PUBLIC_KEY}


@portal_router.post("/subscribe")
async def subscribe_push_device(
    payload: PushSubscriptionCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse | None = Depends(get_current_user_optional),
) -> dict:
    current_user_id = current_user.id if current_user else None

    if not payload.user_agent:
        payload.user_agent = request.headers.get("user-agent")

    await notification_service.subscribe_device(
        db,
        subscription_data=payload,
        user_id=current_user_id,
    )
    return {"success": True, "message": "Đăng ký nhận thông báo đẩy thành công"}


@portal_router.post("/unsubscribe")
async def unsubscribe_push_device(
    payload: PushSubscriptionUnsubscribe,
    db: AsyncSession = Depends(get_db),
) -> dict:
    await notification_service.unsubscribe_device(db, endpoint=payload.endpoint)
    return {"success": True, "message": "Hủy đăng ký nhận thông báo đẩy thành công"}

