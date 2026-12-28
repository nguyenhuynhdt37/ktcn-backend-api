import re

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import (
    AppException,
    ForbiddenException,
    app_exception_handler,
    general_exception_handler,
    http_exception_handler,
    validation_exception_handler,
)
from app.modules.audit.service import log_action
from app.modules.auth.dependencies import require_admin
from app.modules.auth.schemas import UserResponse
from app.modules.setting.chrome_schemas import (
    ChromeDraftRequest,
    ChromePortal,
    ChromeRestoreRequest,
    ChromeRevisionRequest,
    ChromeSlot,
    ChromeState,
    ChromeUnpublishRequest,
)
from app.modules.setting.chrome_service import chrome_service
from app.modules.setting.schemas import SiteSettingsPayload, SiteSettingsResponse
from app.modules.setting.service import setting_service


class PrivateSettingsRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def private_handler(request: Request) -> Response:
            try:
                response = await handler(request)
            except AppException as exc:
                response = await app_exception_handler(request, exc)
            except RequestValidationError as exc:
                response = await validation_exception_handler(request, exc)
            except HTTPException as exc:
                response = await http_exception_handler(request, exc)
            except Exception as exc:
                response = await general_exception_handler(request, exc)
            response.headers["Cache-Control"] = "private, no-store"
            return response

        return private_handler


async def settings_write_guard(request: Request) -> None:
    origin = request.headers.get("origin")
    allowed = [o for o in settings.BACKEND_CORS_ORIGINS if o and o != "*"]
    local_dev = (
        settings.ENV == "development"
        and origin is not None
        and re.fullmatch(r"https?://(localhost|127\.0\.0\.1)(:\d+)?", origin)
    )
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site" or (
        origin is not None and origin not in allowed and not local_dev
    ):
        raise ForbiddenException(
            "Request origin is not allowed", "CHROME_ORIGIN_REJECTED"
        )
    content_type = request.headers.get("content-type", "").split(";", 1)[0]
    if content_type.strip().lower() != "application/json":
        raise AppException(415, "UNSUPPORTED_MEDIA_TYPE", "Use application/json")


admin_router = APIRouter(
    route_class=PrivateSettingsRoute, dependencies=[Depends(require_admin)]
)
portal_router = APIRouter()


@portal_router.get("", response_model=SiteSettingsResponse)
async def get_site_settings_portal(
    db: AsyncSession = Depends(get_db),
) -> SiteSettingsResponse:
    """
    [Portal Website] Lấy cấu hình giao diện công khai (Logo, Footer, thông tin liên hệ).
    """
    return await setting_service.get_site_settings(db)


@admin_router.get("", response_model=SiteSettingsResponse)
async def get_site_settings_admin(
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> SiteSettingsResponse:
    """
    [Admin CMS] Lấy cấu hình giao diện (Logo, Footer, thông tin liên hệ).
    """
    return await setting_service.get_site_settings(db)


@admin_router.put(
    "",
    response_model=SiteSettingsResponse,
    dependencies=[Depends(settings_write_guard)],
)
async def update_site_settings_admin(
    request: Request,
    payload: SiteSettingsPayload,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> SiteSettingsResponse:
    """
    [Admin CMS] Cập nhật cấu hình giao diện (Logo, Footer, thông tin liên hệ).
    """
    updated = await setting_service.update_site_settings(db, payload)
    await log_action(
        db,
        current_user,
        "SETTING_UPDATED",
        "setting",
        None,
        payload.model_dump(),
        request,
    )
    await db.commit()

    # Làm mới cache tri thức chatbot để đồng bộ thông tin liên hệ ngay lập tức
    try:
        from app.modules.chatbot.routers import invalidate_knowledge_cache

        await invalidate_knowledge_cache()
    except Exception:
        pass

    return updated


@admin_router.get("/chrome/{slot}", response_model=ChromeState)
async def get_chrome_state(
    slot: ChromeSlot,
    db: AsyncSession = Depends(get_db),
) -> ChromeState:
    return await chrome_service.get_state(db, slot)


@admin_router.put(
    "/chrome/{slot}/draft",
    response_model=ChromeState,
    dependencies=[Depends(settings_write_guard)],
)
async def save_chrome_draft(
    slot: ChromeSlot,
    payload: ChromeDraftRequest,
    request: Request,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ChromeState:
    return await chrome_service.update(db, slot, payload, current_user, request)


@admin_router.post(
    "/chrome/{slot}/publish",
    response_model=ChromeState,
    dependencies=[Depends(settings_write_guard)],
)
async def publish_chrome_draft(
    slot: ChromeSlot,
    payload: ChromeRevisionRequest,
    request: Request,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ChromeState:
    return await chrome_service.update(db, slot, payload, current_user, request)


@admin_router.post(
    "/chrome/{slot}/restore",
    response_model=ChromeState,
    dependencies=[Depends(settings_write_guard)],
)
async def restore_chrome_version(
    slot: ChromeSlot,
    payload: ChromeRestoreRequest,
    request: Request,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ChromeState:
    return await chrome_service.update(db, slot, payload, current_user, request)


@admin_router.post(
    "/chrome/{slot}/unpublish",
    response_model=ChromeState,
    dependencies=[Depends(settings_write_guard)],
)
async def unpublish_chrome(
    slot: ChromeSlot,
    payload: ChromeUnpublishRequest,
    request: Request,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ChromeState:
    return await chrome_service.update(db, slot, payload, current_user, request)


@portal_router.get("/chrome", response_model=ChromePortal)
async def get_published_chrome(
    db: AsyncSession = Depends(get_db),
) -> ChromePortal:
    return await chrome_service.get_published(db)
