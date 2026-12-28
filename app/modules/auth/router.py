import hashlib
import uuid

import redis.asyncio as aioredis
from fastapi import APIRouter, Cookie, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import (
    BadRequestException,
    ForbiddenException,
    TooManyRequestsException,
    UnauthorizedException,
)
from app.core.security import decode_access_token
from app.modules.audit.service import log_action
from app.modules.auth.dependencies import (
    get_current_user,
    require_admin,
    require_self_or_admin,
)
from app.modules.auth.schemas import (
    ActiveDeviceResponse,
    AnomalyReportResponse,
    LockUserResponse,
    LoginHistoryResponse,
    Token,
    UserCreate,
    UserDetailResponse,
    UserListItemResponse,
    UserListResponse,
    UserLogin,
    UserResponse,
    UserSessionResponse,
    UserUpdate,
    _extract_department_name,
    _normalize_user_role,
)
from app.modules.auth.service import AuthService, ensure_can_manage_user, hash_token
from app.shared.client_ip import get_client_ip
from app.shared.rate_limiter import check_rate_limit, clear_memory_rate_limit
from app.shared.redis import get_redis, is_redis_temporarily_unavailable

router = APIRouter(prefix="/auth", tags=["Authentication"])
users_router = APIRouter(prefix="/users", tags=["Users"])
auth_service = AuthService()


def set_auth_cookies(response: Response, access_token: str, refresh_token: str, request: Request | None = None) -> None:
    """
    Helper to set the secure, HttpOnly access and refresh token cookies.
    """
    secure = settings.COOKIE_SECURE
    # SameSite luôn theo cấu hình (mặc định "lax"). Không tự hạ xuống "none" khi
    # chạy HTTPS: "none" khiến trình duyệt gửi cookie trong request từ site khác (CSRF).
    # Môi trường nào thật sự cần cross-site (vd: FE localhost gọi API staging) thì
    # đặt COOKIE_SAMESITE=none riêng cho môi trường đó.
    samesite = settings.COOKIE_SAMESITE.lower()

    if request:
        if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
            secure = True
    if samesite == "none":
        secure = True  # trình duyệt từ chối SameSite=None nếu thiếu Secure

    session_max_age = settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60

    response.set_cookie(
        key="access_token",
        value=access_token,
        httponly=True,
        secure=secure,
        samesite=samesite,
        # JWT bên trong tự hết hạn sau ACCESS_TOKEN_EXPIRE_MINUTES. Cookie được giữ
        # lâu bằng phiên để server trả EXPIRED_ACCESS_TOKEN (client tự refresh)
        # thay vì MISSING_ACCESS_TOKEN (client coi như đã đăng xuất).
        max_age=session_max_age,
        path="/",
    )
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        httponly=True,
        secure=secure,
        samesite=samesite,
        max_age=session_max_age,
        path="/",  # Accessible system-wide
    )


@router.post("/login", response_model=Token)
async def login(
    request: Request,
    response: Response,
    credentials: UserLogin,
    db: AsyncSession = Depends(get_db),
    redis_client: aioredis.Redis = Depends(get_redis),
) -> Token:
    """
    Log in with username and password to get a short-lived access token in HttpOnly cookie
    and a secure refresh token in HttpOnly cookie.
    Rate limited: 5 failed attempts per minute per account and IP. The rate limit
    middleware adds a per-IP ceiling (RATE_LIMIT_LOGIN) across all accounts.
    """
    ip_address = get_client_ip(request)
    user_agent = request.headers.get("user-agent")

    # Rate limiting check
    account = hashlib.sha256(credentials.username.encode()).hexdigest()[:32]
    rate_key = f"rate_limit:login:{ip_address}:{account}"
    allowed, remaining, retry_after = await check_rate_limit(
        redis_client, rate_key, max_attempts=5, window_seconds=60
    )
    if not allowed:
        raise TooManyRequestsException(
            message=f"Quá nhiều lần đăng nhập thất bại. Vui lòng thử lại sau {retry_after} giây.",
            details={"retry_after": retry_after},
        )

    token_data, raw_refresh_token = await auth_service.authenticate(
        db, credentials, ip_address, user_agent
    )

    # Reset rate limit counter on successful login
    clear_memory_rate_limit(rate_key)
    if not is_redis_temporarily_unavailable():
        try:
            await redis_client.delete(rate_key)
        except Exception:
            pass

    # Audit log: successful login (extract user_id from JWT)
    jwt_payload = decode_access_token(token_data.access_token)
    login_user_id = uuid.UUID(jwt_payload["sub"])
    login_actor = UserResponse(
        id=login_user_id, username=credentials.username, email="",
        is_active=True,
    )
    await log_action(db, login_actor, "AUTH_LOGIN", "session", None, {"ip": ip_address}, request)
    await db.commit()

    set_auth_cookies(response, token_data.access_token, raw_refresh_token, request)
    return token_data


@router.post("/refresh", response_model=Token)
async def refresh_token(
    request: Request,
    response: Response,
    refresh_token: str | None = Cookie(None),
    db: AsyncSession = Depends(get_db),
) -> Token:
    """
    Acquire a new access token and rotate the refresh token.
    Reads raw refresh token from HttpOnly cookie.
    """
    if not refresh_token:
        raise UnauthorizedException(
            message="Thiếu token làm mới trong cookie",
            error_code="MISSING_REFRESH_TOKEN"
        )

    ip_address = get_client_ip(request)
    user_agent = request.headers.get("user-agent")

    token_data, new_raw_refresh_token = await auth_service.rotate_refresh_token(
        db, refresh_token, ip_address, user_agent
    )

    set_auth_cookies(response, token_data.access_token, new_raw_refresh_token, request)
    return token_data


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    refresh_token: str | None = Cookie(None),
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    """
    Logs out the user by revoking the current session's refresh token.
    Clears both access and refresh token cookies.
    """
    if refresh_token:
        await auth_service.logout(db, refresh_token)

    await log_action(db, current_user, "AUTH_LOGOUT", "session", None, None, request)
    await db.commit()

    response.delete_cookie(key="access_token", path="/")
    response.delete_cookie(key="refresh_token", path="/")
    return {"success": True}


@router.get("/devices", response_model=list[ActiveDeviceResponse])
async def list_devices(
    refresh_token: str | None = Cookie(None),
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ActiveDeviceResponse]:
    """
    List all active devices/sessions for the authenticated user.
    """
    current_token_hash = hash_token(refresh_token) if refresh_token else None
    return await auth_service.list_active_devices(
        db, current_user.id, current_token_hash
    )


@router.post("/devices/{device_id}/revoke")
async def revoke_device(
    request: Request,
    device_id: uuid.UUID,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    """
    Terminates a specific device session.
    """
    await auth_service.revoke_device(db, current_user.id, device_id)
    await log_action(db, current_user, "DEVICE_REVOKED", "session", device_id, None, request)
    await db.commit()
    return {"success": True}


@router.post("/logout-all")
async def logout_all_devices(
    request: Request,
    response: Response,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    """
    Logs out from all devices by revoking all active sessions for the current user.
    """
    await auth_service.logout_all(db, current_user.id)
    await log_action(db, current_user, "AUTH_LOGOUT_ALL", "session", None, None, request)
    await db.commit()
    response.delete_cookie(key="access_token", path="/")
    response.delete_cookie(key="refresh_token", path="/")
    return {"success": True}


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: UserResponse = Depends(get_current_user)) -> UserResponse:
    """
    Retrieves profile information for the currently authenticated user.
    """
    return current_user


@users_router.get("/check-email")
async def check_email_exists(
    email: str,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    Kiểm tra xem email đã tồn tại trong hệ thống hay chưa.
    Yêu cầu: Admin
    """
    exists = await auth_service.check_email_exists(db, email)
    return {"exists": exists}


@users_router.get("", response_model=UserListResponse)
async def list_users(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = None,
    is_active: bool | None = None,
    is_deleted: bool = False,
    role: str | None = None,
    role_code: str | None = None,
    department_id: uuid.UUID | None = None,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> UserListResponse:
    """
    Get a paginated, filtered list of users (chỉ dành cho Admin).
    """
    effective_role = role or role_code
    items, total, total_pages = await auth_service.get_users_page(
        db,
        page=page,
        page_size=page_size,
        search=search,
        is_active=is_active,
        is_deleted=is_deleted,
        search_contact=True,
        role=effective_role,
        department_id=department_id,
    )
    protocol = "https" if settings.MINIO_SECURE else "http"
    list_items = []
    for item in items:
        avatar_url = item.avatar.object_key if item.avatar else item.avatar_url
        if avatar_url and avatar_url != "http://example.com/avatar.jpg":
            prefix = "/api/v1/portal/media/file/"
            if avatar_url.startswith(prefix):
                avatar_url = avatar_url.replace(prefix, "")
            if not (avatar_url.startswith("http://") or avatar_url.startswith("https://")):
                avatar_url = f"{protocol}://{settings.MINIO_ENDPOINT}/{settings.MINIO_BUCKET}/{avatar_url}"
        else:
            avatar_url = None

        resolved_role = _normalize_user_role(
            item.username, getattr(item, "role", None), item.is_admin
        )
        dept_name = getattr(item, "department_name", None) or _extract_department_name(
            getattr(item, "department", None)
        )

        list_items.append(
            UserListItemResponse(
                id=item.id,
                username=item.username,
                email=item.email,
                phone=item.phone,
                full_name=item.full_name,
                avatar_url=avatar_url,
                role=resolved_role,
                roles=[resolved_role],
                department_id=getattr(item, "department_id", None),
                department_name=dept_name,
                is_active=item.is_active,
                is_admin=resolved_role in ("super_admin", "admin"),
                last_login=item.last_login,
                created_at=item.created_at,
            )
        )

    return UserListResponse(
        items=list_items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@users_router.post("", response_model=UserDetailResponse)
async def create_user(
    request: Request,
    payload: UserCreate,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> UserDetailResponse:
    """
    Tạo một tài khoản thành viên mới trong hệ thống.
    """
    user = await auth_service.create_user(db, payload, current_user)
    await log_action(
        db, current_user, "USER_CREATED", "user", user.id,
        {
            "username": user.username,
            "email": user.email,
            "role": user.role,
            "department_id": str(user.department_id) if user.department_id else None,
        },
        request,
    )
    await db.commit()
    return UserDetailResponse.model_validate(user)


@users_router.get("/check-username")
async def check_username_exists(
    username: str,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    Kiểm tra xem username đã tồn tại trong hệ thống hay chưa.
    Yêu cầu: Admin
    """
    exists = await auth_service.check_username_exists(db, username)
    return {"exists": exists}


async def require_managed_account(db: AsyncSession, actor: UserResponse, user_id: uuid.UUID) -> None:
    require_self_or_admin(actor, user_id)
    if actor.id != user_id and actor.role != "super_admin":
        ensure_can_manage_user(await auth_service.get_user_detail(db, user_id), actor)


@users_router.get("/{user_id}", response_model=UserDetailResponse)
async def get_user_detail(
    user_id: uuid.UUID,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserDetailResponse:
    """
    Lấy thông tin chi tiết một thành viên theo ID.
    """
    require_self_or_admin(current_user, user_id)
    user = await auth_service.get_user_detail(db, user_id)
    ensure_can_manage_user(user, current_user)
    return UserDetailResponse.model_validate(user)


@users_router.put("/{user_id}", response_model=UserDetailResponse)
async def update_user(
    request: Request,
    response: Response,
    user_id: uuid.UUID,
    payload: UserUpdate,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserDetailResponse:
    """
    Cập nhật thông tin chi tiết hoặc vai trò của thành viên.
    """

    if not current_user.is_admin and current_user.id != user_id:
        raise ForbiddenException(
            message="Chỉ Admin mới có quyền cập nhật thông tin hoặc cấp lại mật khẩu cho thành viên khác",
            error_code="FORBIDDEN_ACCESS"
        )

    changes = payload.model_dump(mode="json", exclude_unset=True)
    if "password" in changes:
        changes["password"] = "***"
    user = await auth_service.update_user(db, user_id, payload, current_user)
    await log_action(db, current_user, "USER_UPDATED", "user", user_id, changes, request)
    await db.commit()
    detail = UserDetailResponse.model_validate(user)
    if payload.password is not None and user_id == current_user.id:
        # Mật khẩu vừa đổi đã vô hiệu hoá token hiện tại -> cấp phiên mới cho chính thiết bị này
        token_data, raw_refresh_token = await auth_service.issue_session(
            db, user_id, get_client_ip(request), request.headers.get("user-agent")
        )
        set_auth_cookies(response, token_data.access_token, raw_refresh_token, request)
    return detail


@users_router.delete("/{user_id}")
async def delete_user(
    request: Request,
    user_id: uuid.UUID,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    Xóa tài khoản thành viên khỏi hệ thống (soft delete).
    """
    await auth_service.delete_user(db, user_id, current_user)
    await log_action(db, current_user, "USER_DELETED", "user", user_id, None, request)
    await db.commit()
    return {"success": True}


@users_router.post("/{user_id}/restore", response_model=UserDetailResponse)
async def restore_user(
    request: Request,
    user_id: uuid.UUID,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> UserDetailResponse:
    """
    Khôi phục tài khoản thành viên bị xóa mềm (chỉ dành cho Admin).
    """
    user = await auth_service.restore_user(db, user_id, current_user)
    await log_action(db, current_user, "USER_RESTORED", "user", user_id, None, request)
    await db.commit()
    return UserDetailResponse.model_validate(user)



# ─── Account Activity Endpoints ───────────────────────────────────────────────

@users_router.get("/{user_id}/sessions", response_model=list[UserSessionResponse])
async def get_user_sessions(
    user_id: uuid.UUID,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[UserSessionResponse]:
    """
    Lấy danh sách tất cả phiên đăng nhập (còn hạn) của một tài khoản.
    Bao gồm cả phiên đang hoạt động và đã bị thu hồi.
    """
    await require_managed_account(db, current_user, user_id)
    return await auth_service.get_user_sessions(db, user_id)


@users_router.get("/{user_id}/login-history", response_model=LoginHistoryResponse)
async def get_login_history(
    user_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: str | None = None,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> LoginHistoryResponse:
    """
    Lấy lịch sử đăng nhập có phân trang của một tài khoản.
    Có thể lọc theo trạng thái: 'success' hoặc 'failed'.
    """
    await require_managed_account(db, current_user, user_id)
    return await auth_service.get_login_history(
        db, user_id, page=page, page_size=page_size, status=status
    )


@users_router.post("/{user_id}/sessions/{session_id}/revoke")
async def revoke_user_session(
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    """
    Thu hồi (đăng xuất từ xa) một phiên đăng nhập cụ thể của người dùng.
    """
    await require_managed_account(db, current_user, user_id)
    await auth_service.revoke_user_session(db, user_id, session_id)
    return {"success": True}


@users_router.post("/{user_id}/sessions/revoke-all")
async def revoke_all_user_sessions(
    user_id: uuid.UUID,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """
    Thu hồi tất cả phiên đăng nhập đang hoạt động của người dùng.
    """
    await require_managed_account(db, current_user, user_id)
    revoked_count = await auth_service.revoke_all_user_sessions(db, user_id)
    return {"success": True, "revoked_count": revoked_count}


@users_router.post("/{user_id}/lock", response_model=LockUserResponse)
async def lock_user(
    request: Request,
    user_id: uuid.UUID,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> LockUserResponse:
    """
    Khoá tài khoản người dùng.
    """
    if current_user.id == user_id:
        raise BadRequestException("Bạn không thể tự khóa tài khoản của mình")
    await require_managed_account(db, current_user, user_id)
    result = await auth_service.lock_user(db, user_id)
    await log_action(db, current_user, "USER_LOCKED", "user", user_id, None, request)
    await db.commit()
    return result


@users_router.post("/{user_id}/unlock", response_model=LockUserResponse)
async def unlock_user(
    request: Request,
    user_id: uuid.UUID,
    current_user: UserResponse = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> LockUserResponse:
    """
    Mở khoá tài khoản người dùng.
    """
    await require_managed_account(db, current_user, user_id)
    result = await auth_service.unlock_user(db, user_id)
    await log_action(db, current_user, "USER_UNLOCKED", "user", user_id, None, request)
    await db.commit()
    return result


@users_router.get("/{user_id}/anomalies", response_model=AnomalyReportResponse)
async def get_anomaly_report(
    user_id: uuid.UUID,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AnomalyReportResponse:
    """
    Tạo báo cáo phát hiện hành vi bất thường cho một tài khoản.
    Phân tích: brute-force, IP mới, giờ đăng nhập bất thường, quá nhiều phiên.
    """
    await require_managed_account(db, current_user, user_id)
    return await auth_service.get_anomaly_report(db, user_id)
