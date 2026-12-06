"""
Admin Profile Management Router.
Prefix: /api/v1/admin/profile
Tất cả endpoint chỉ thao tác trên tài khoản của user đang đăng nhập.
"""

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.audit.models import AuditLog
from app.modules.audit.schemas import AuditLogResponse
from app.modules.audit.service import log_action
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schemas import (
    ChangePasswordRequest,
    LoginHistoryResponse,
    MyProfileResponse,
    ProfileUpdateRequest,
    UserResponse,
    UserSessionResponse,
    _extract_department_name,
    _normalize_user_role,
)
from app.modules.auth.service import AuthService

router = APIRouter()
auth_service = AuthService()

def _resolve_avatar_url(user) -> str | None:
    """Resolve avatar URL từ avatar relation hoặc avatar_url cột."""
    avatar_url = user.avatar.object_key if user.avatar else user.avatar_url
    if not avatar_url or avatar_url == "http://example.com/avatar.jpg":
        return None
    if avatar_url.startswith("http://") or avatar_url.startswith("https://") or avatar_url.startswith("data:"):
        return avatar_url
    from app.core.config import settings
    protocol = "https" if settings.MINIO_SECURE else "http"
    prefix = "/api/v1/portal/media/file/"
    if avatar_url.startswith(prefix):
        avatar_url = avatar_url.replace(prefix, "")
    return f"{protocol}://{settings.MINIO_ENDPOINT}/{settings.MINIO_BUCKET}/{avatar_url}"
def _build_profile_response(user, roles: list[str]) -> MyProfileResponse:
    """Chuyển User entity thành MyProfileResponse."""
    resolved_role = _normalize_user_role(
        user.username, getattr(user, "role", None), user.is_admin
    )
    return MyProfileResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        phone=user.phone,
        full_name=user.full_name,
        bio=user.bio,
        title=user.title,
        avatar_url=_resolve_avatar_url(user),
        role=resolved_role,
        roles=roles or [resolved_role],
        department_id=getattr(user, "department_id", None),
        department_name=getattr(user, "department_name", None)
        or _extract_department_name(getattr(user, "department", None)),
        is_active=user.is_active,
        is_admin=resolved_role in ("super_admin", "admin"),
        last_login=user.last_login,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


@router.get("", response_model=MyProfileResponse)
async def get_my_profile(
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MyProfileResponse:
    """
    Lấy thông tin hồ sơ chi tiết của tài khoản đang đăng nhập.
    """
    user = await auth_service.get_my_profile(db, current_user.id)
    return _build_profile_response(user, current_user.roles)


@router.put("", response_model=MyProfileResponse)
async def update_my_profile(
    request: Request,
    payload: ProfileUpdateRequest,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MyProfileResponse:
    """
    Cập nhật hồ sơ cá nhân (full_name, phone, bio, title, avatar_id).
    Không cho phép đổi username, email, is_active.
    """
    changes = {k: v for k, v in payload.model_dump(exclude_unset=True).items()}
    user = await auth_service.update_my_profile(db, current_user.id, payload)
    await log_action(db, current_user, "PROFILE_UPDATED", "user", current_user.id, changes, request)
    await db.commit()
    return _build_profile_response(user, current_user.roles)


@router.put("/password")
async def change_password(
    request: Request,
    response: Response,
    payload: ChangePasswordRequest,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    Đổi mật khẩu. Yêu cầu nhập đúng mật khẩu hiện tại.
    """
    await auth_service.change_password(
        db, current_user.id, payload.current_password, payload.new_password
    )
    await log_action(db, current_user, "PASSWORD_CHANGED", "user", current_user.id, None, request)
    await db.commit()

    # Đổi mật khẩu làm mất hiệu lực mọi phiên & access token cũ (kể cả trên thiết bị khác).
    # Cấp lại phiên mới cho thiết bị hiện tại để người dùng không bị đăng xuất.
    from app.modules.auth.router import set_auth_cookies
    from app.shared.client_ip import get_client_ip
    token_data, raw_refresh_token = await auth_service.issue_session(
        db, current_user.id, get_client_ip(request), request.headers.get("user-agent")
    )
    set_auth_cookies(response, token_data.access_token, raw_refresh_token, request)
    return {
        "success": True,
        "message": "Đổi mật khẩu thành công",
        "access_token": token_data.access_token,
        "token_type": "bearer",
    }


@router.get("/sessions", response_model=list[UserSessionResponse])
async def get_my_sessions(
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[UserSessionResponse]:
    """
    Lấy danh sách phiên đăng nhập của tài khoản hiện tại.
    """
    return await auth_service.get_user_sessions(db, current_user.id)


@router.get("/login-history", response_model=LoginHistoryResponse)
async def get_my_login_history(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: str | None = None,
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> LoginHistoryResponse:
    """
    Lấy lịch sử đăng nhập của tài khoản hiện tại.
    """
    return await auth_service.get_login_history(
        db, current_user.id, page=page, page_size=page_size, status=status
    )


@router.get("/activity")
async def get_my_activity(
    limit: int = Query(10, ge=1, le=50),
    current_user: UserResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    Lấy nhật ký hoạt động gần đây của tài khoản hiện tại từ bảng audit_logs.
    Mặc định trả 10 bản ghi gần nhất.
    """

    stmt = (
        select(AuditLog)
        .where(AuditLog.actor_id == current_user.id)
        .order_by(desc(AuditLog.created_at))
        .limit(limit)
    )
    result = await db.execute(stmt)
    items = result.scalars().all()

    count_stmt = select(func.count()).select_from(
        select(AuditLog.id).where(AuditLog.actor_id == current_user.id).subquery()
    )
    total = await db.scalar(count_stmt) or 0

    return {
        "items": [
            AuditLogResponse(
                id=item.id,
                actor_id=item.actor_id,
                actor_username=item.actor_username,
                action=item.action,
                target_type=item.target_type,
                target_id=item.target_id,
                changes=item.changes,
                ip_address=item.ip_address,
                user_agent=item.user_agent,
                created_at=item.created_at,
            )
            for item in items
        ],
        "total": total,
    }
