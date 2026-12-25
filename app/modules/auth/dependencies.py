import uuid
from datetime import UTC

import jwt
from fastapi import Cookie, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import ForbiddenException, UnauthorizedException
from app.core.security import decode_access_token
from app.modules.auth.models import User
from app.modules.auth.schemas import (
    FacultyPermission,
    TokenPayload,
    UserResponse,
    _extract_department_name,
    _normalize_user_role,
)


def resolve_avatar_url(avatar_url: str | None) -> str | None:
    if not avatar_url or avatar_url == "http://example.com/avatar.jpg":
        return None
    if avatar_url.startswith(("http://", "https://", "data:")):
        return avatar_url

    protocol = "https" if settings.MINIO_SECURE else "http"
    prefix = "/api/v1/portal/media/file/"
    if avatar_url.startswith(prefix):
        avatar_url = avatar_url.replace(prefix, "")
    return f"{protocol}://{settings.MINIO_ENDPOINT}/{settings.MINIO_BUCKET}/{avatar_url}"


reusable_oauth2_optional = HTTPBearer(auto_error=False)


def require_self_or_admin(current_user: UserResponse, user_id: uuid.UUID) -> None:
    if current_user.id != user_id and not current_user.is_admin:
        raise ForbiddenException(message="Bạn không có quyền truy cập tài khoản này")


def is_token_stale(user: User, issued_at: int | None) -> bool:
    """
    Access tokens are stateless, so a password change/reset must invalidate
    every token issued before it (otherwise a stolen token outlives the reset).
    """
    changed_at = getattr(user, "password_changed_at", None)
    if changed_at is None:
        return False
    if issued_at is None:
        return True
    if changed_at.tzinfo is None:
        changed_at = changed_at.replace(tzinfo=UTC)
    return issued_at < int(changed_at.timestamp())


def resolve_user_access(user: User) -> tuple[str, list[str], bool]:
    role = _normalize_user_role(
        getattr(user, "username", None),
        getattr(user, "role", None),
        getattr(user, "is_admin", False),
    )
    is_admin = role in ("super_admin", "admin")
    return role, [role], is_admin


async def resolve_user_department_context(
    db: AsyncSession, department_id: uuid.UUID | None
) -> tuple[str | None, list[uuid.UUID]]:
    """
    Lấy tên Khoa/Đơn vị và tập allowed_department_ids (gồm department_id gốc và các bộ môn con).
    """
    if department_id is None:
        return None, []

    from app.modules.department.models import Department

    stmt = select(Department).where(
        Department.deleted_at.is_(None),
        or_(
            Department.id == department_id,
            Department.parent_id == department_id,
        ),
    )
    res = await db.execute(stmt)
    scalars = getattr(res, "scalars", None)
    if not callable(scalars):
        return None, [department_id]

    depts = list(scalars().all())
    root_dept = next((d for d in depts if d.id == department_id), None)
    if root_dept is None or not getattr(root_dept, "is_active", True):
        return None, []

    dept_name = _extract_department_name(root_dept)
    allowed: list[uuid.UUID] = [d.id for d in depts]
    return dept_name, allowed


async def _build_user_response(db: AsyncSession, user: User) -> UserResponse:
    role, roles, is_admin = resolve_user_access(user)
    raw_avatar = user.avatar.object_key if getattr(user, "avatar", None) else getattr(user, "avatar_url", None)
    avatar_url = resolve_avatar_url(raw_avatar)
    department_id = getattr(user, "department_id", None)
    department_name, allowed_department_ids = await resolve_user_department_context(
        db, department_id
    )

    return UserResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        full_name=user.full_name,
        avatar_url=avatar_url,
        role=role,
        roles=roles,
        is_active=user.is_active,
        is_admin=is_admin,
        department_id=department_id,
        department_name=department_name,
        allowed_department_ids=allowed_department_ids,
        can_manage_programs=getattr(user, "can_manage_programs", True),
        article_category_ids=getattr(user, "article_category_ids", None),
        faculty_permissions=getattr(user, "faculty_permissions", None),
    )


async def get_current_user_optional(
    access_token: str | None = Cookie(None),
    http_auth: HTTPAuthorizationCredentials | None = Depends(reusable_oauth2_optional),
    db: AsyncSession = Depends(get_db),
) -> UserResponse | None:
    """
    Optional user authentication. Returns UserResponse if a valid token is provided,
    otherwise returns None without raising UnauthorizedException.
    """
    token = access_token
    if not token and http_auth:
        token = http_auth.credentials

    if not token:
        return None

    try:
        payload = decode_access_token(token)
        token_data = TokenPayload(**payload)
        if token_data.sub is None:
            return None
        user_uuid = uuid.UUID(token_data.sub)
    except Exception:
        return None

    stmt = select(User).where(User.id == user_uuid).options(joinedload(User.avatar))
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    if (
        user is None
        or not user.is_active
        or getattr(user, "deleted_at", None) is not None
        or is_token_stale(user, token_data.iat)
    ):
        return None

    return await _build_user_response(db, user)


async def get_current_user(
    access_token: str | None = Cookie(None),
    http_auth: HTTPAuthorizationCredentials | None = Depends(reusable_oauth2_optional),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """
    Retrieves the currently authenticated user by decoding the JWT access token
    and querying the PostgreSQL database.
    """
    token = access_token
    if not token and http_auth:
        token = http_auth.credentials

    if not token:
        raise UnauthorizedException(
            message="Chưa đăng nhập hoặc phiên làm việc hết hạn",
            error_code="MISSING_ACCESS_TOKEN",
        )

    try:
        payload = decode_access_token(token)
        token_data = TokenPayload(**payload)
        if token_data.sub is None:
            raise UnauthorizedException(
                message="Access token thiếu thông tin định danh",
                error_code="INVALID_ACCESS_TOKEN",
            )
    except jwt.ExpiredSignatureError as err:
        raise UnauthorizedException(
            message="Access token đã hết hạn",
            error_code="EXPIRED_ACCESS_TOKEN",
        ) from err
    except (jwt.PyJWTError, ValueError) as err:
        raise UnauthorizedException(
            message="Access token không hợp lệ",
            error_code="INVALID_ACCESS_TOKEN",
        ) from err

    try:
        user_uuid = uuid.UUID(token_data.sub)
    except ValueError as err:
        raise UnauthorizedException(
            message="Định dạng định danh token không hợp lệ",
            error_code="INVALID_ACCESS_TOKEN",
        ) from err

    stmt = select(User).where(User.id == user_uuid).options(joinedload(User.avatar))
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    if user is None or getattr(user, "deleted_at", None) is not None:
        raise UnauthorizedException(
            message="Không tìm thấy người dùng",
            error_code="USER_NOT_FOUND",
        )
    if not user.is_active:
        raise UnauthorizedException(
            message="Tài khoản người dùng đã bị khóa hoặc chưa kích hoạt",
            error_code="INACTIVE_USER",
        )
    if is_token_stale(user, token_data.iat):
        raise UnauthorizedException(
            message="Phiên đăng nhập không còn hiệu lực, vui lòng đăng nhập lại",
            error_code="INVALID_ACCESS_TOKEN",
        )

    return await _build_user_response(db, user)


async def require_admin(
    current_user: UserResponse = Depends(get_current_user),
) -> UserResponse:
    if not current_user.is_admin:
        raise ForbiddenException(message="Thao tác này yêu cầu quyền quản trị viên")
    return current_user


async def require_super_admin(
    current_user: UserResponse = Depends(get_current_user),
) -> UserResponse:
    if current_user.role != "super_admin":
        raise ForbiddenException(message="Thao tác này chỉ dành cho superadmin")
    return current_user


async def require_faculty_or_admin(
    current_user: UserResponse = Depends(get_current_user),
) -> UserResponse:
    if current_user.is_admin:
        return current_user
    if current_user.role == "faculty_admin":
        if not current_user.department_id:
            raise ForbiddenException(
                message="Tài khoản Khoa chưa được gán đơn vị quản lý"
            )
        if not current_user.allowed_department_ids:
            raise ForbiddenException(
                message="Đơn vị quản lý của Tài khoản Khoa không tồn tại hoặc đã ngừng hoạt động"
            )
        return current_user
    raise ForbiddenException(
        message="Thao tác này chỉ dành cho Quản trị viên hoặc Tài khoản Khoa"
    )


def has_faculty_permission(
    user: UserResponse, permission: FacultyPermission
) -> bool:
    return (
        user.is_admin
        or user.role != "faculty_admin"
        or user.faculty_permissions is None
        or permission in user.faculty_permissions
    )


def ensure_faculty_permission(user: UserResponse, permission: FacultyPermission) -> None:
    if not has_faculty_permission(user, permission):
        raise ForbiddenException(message="Tài khoản Khoa chưa được cấp quyền cho chức năng này.")


def require_faculty_permission(permission: FacultyPermission):
    async def require_access(
        user: UserResponse = Depends(require_faculty_or_admin),
    ) -> UserResponse:
        ensure_faculty_permission(user, permission)
        return user

    return require_access


async def require_article_access(
    user: UserResponse = Depends(get_current_user),
) -> UserResponse:
    ensure_faculty_permission(user, "article")
    return user


async def require_translation_access(
    user: UserResponse = Depends(get_current_user),
) -> UserResponse:
    """Quản trị viên, cộng tác viên viết bài và tài khoản Khoa có quyền soạn nội dung chữ."""
    if not any(
        has_faculty_permission(user, permission)
        for permission in ("article", "department", "staff")
    ):
        raise ForbiddenException(message="Tài khoản của bạn chưa được cấp quyền dịch nội dung.")
    return user


async def get_allowed_department_ids(
    db: AsyncSession, current_user: UserResponse
) -> set[uuid.UUID] | None:
    """
    Trả về None nếu là Admin (toàn quyền), hoặc set UUID các đơn vị được phép quản lý nếu là faculty_admin.
    Ném ForbiddenException nếu là collaborator hoặc tài khoản khoa không có đơn vị hợp lệ.
    """
    if current_user.is_admin:
        return None
    if current_user.role != "faculty_admin" or not current_user.department_id:
        raise ForbiddenException(
            message="Bạn không có quyền quản lý dữ liệu cấp Khoa/Đơn vị"
        )
    if current_user.allowed_department_ids:
        return set(current_user.allowed_department_ids)
    _, allowed = await resolve_user_department_context(db, current_user.department_id)
    if not allowed:
        raise ForbiddenException(
            message="Đơn vị được gán cho tài khoản Khoa không tồn tại hoặc đã ngừng hoạt động"
        )
    return set(allowed)


def ensure_department_in_scope(
    department_id: uuid.UUID | None,
    allowed_ids: set[uuid.UUID] | None,
    message: str = "Bạn không có quyền thao tác trên Khoa/Đơn vị khác",
) -> None:
    if allowed_ids is None:
        return
    if department_id is None or department_id not in allowed_ids:
        raise ForbiddenException(message=message)
