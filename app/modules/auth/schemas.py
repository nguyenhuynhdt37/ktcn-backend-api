import uuid
from datetime import datetime
from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.modules.media.schemas import MediaItemResponse

UserRole = Literal["super_admin", "admin", "faculty_admin", "collaborator"]
FacultyPermission = Literal["article", "department", "staff", "gallery"]


def _extract_department_name(dept: Any) -> str | None:
    if dept is None:
        return None
    if isinstance(dept, dict):
        return dept.get("name")
    name = getattr(dept, "name", None)
    if name:
        return name
    translations = getattr(dept, "translations", None) or []
    for t in translations:
        lang = getattr(t, "language", None)
        if lang and getattr(lang, "code", None) == "vi" and getattr(t, "name", None):
            return t.name
    for t in translations:
        if getattr(t, "name", None):
            return t.name
    return None


def _normalize_user_role(username: str | None, role: str | None, is_admin: bool | None) -> str:
    if username == "superadmin" or role == "super_admin":
        return "super_admin"
    if role == "admin":
        return "admin"
    if role == "faculty_admin":
        return "faculty_admin"
    if is_admin:
        return "admin"
    if role == "collaborator":
        return "collaborator"
    return "collaborator"


# Áp dụng khi đặt mật khẩu mới; đăng nhập không kiểm tra để mật khẩu cũ vẫn dùng được.
MIN_PASSWORD_LENGTH = 10


class UserLogin(BaseModel):
    """
    Request payload for user login.
    """
    username: str
    password: str


class Token(BaseModel):
    """
    Response schema returning the generated JWT.
    """
    access_token: str
    token_type: str = "bearer"


class TokenPayload(BaseModel):
    """
    Schema representing decoded JWT payload.
    """
    sub: str | None = None
    exp: int | None = None
    iat: float | None = None


class UserResponse(BaseModel):
    """
    Response schema for authenticated user information.
    """
    id: uuid.UUID
    username: str
    email: str
    full_name: str = ""
    avatar_url: str | None = None
    role: str = "collaborator"
    roles: list[str] = []
    is_active: bool = True
    is_admin: bool = False
    department_id: uuid.UUID | None = None
    department_name: str | None = None
    allowed_department_ids: list[uuid.UUID] = []
    can_manage_programs: bool = True
    article_category_ids: list[uuid.UUID] | None = None
    faculty_permissions: list[FacultyPermission] | None = None

    @model_validator(mode="after")
    def sync_role_fields(self) -> "UserResponse":
        if "role" not in self.model_fields_set:
            if "super_admin" in self.roles or self.username == "superadmin":
                self.role = "super_admin"
            elif "admin" in self.roles or self.is_admin:
                self.role = "admin"
            elif "faculty_admin" in self.roles:
                self.role = "faculty_admin"
            else:
                self.role = "collaborator"
        if not self.roles:
            self.roles = [self.role]
        return self



class ActiveDeviceResponse(BaseModel):
    """
    Response schema representing an active user device session.
    """
    id: uuid.UUID
    ip_address: str
    user_agent: str | None = None
    created_at: datetime
    expires_at: datetime
    is_current: bool = False

    model_config = ConfigDict(from_attributes=True)


class UserCompactResponse(BaseModel):
    """
    Compact user info for relationships like author, approver.
    """
    id: uuid.UUID
    username: str
    email: str
    full_name: str
    avatar_url: str | None = None
    
    model_config = ConfigDict(from_attributes=True)


class UserListItemResponse(BaseModel):
    """
    Response schema representing a single user item in a list.
    """
    id: uuid.UUID
    username: str
    email: str
    phone: str | None = None
    full_name: str
    avatar_url: str | None = None
    role: str = "collaborator"
    roles: list[str] = []
    department_id: uuid.UUID | None = None
    department_name: str | None = None
    is_active: bool
    is_admin: bool
    last_login: datetime | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UserListResponse(BaseModel):
    """
    Response schema representing a paginated list of users.
    """
    items: list[UserListItemResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


# ─── Account Activity Schemas ────────────────────────────────────────────────

class UserSessionResponse(BaseModel):
    """
    Response schema for a single active session belonging to a user.
    """
    id: uuid.UUID
    ip_address: str
    user_agent: str | None = None
    created_at: datetime
    expires_at: datetime
    is_revoked: bool = False

    model_config = ConfigDict(from_attributes=True)


class LoginHistoryItemResponse(BaseModel):
    """
    Response schema for a single login attempt record.
    """
    id: uuid.UUID
    ip_address: str
    user_agent: str | None = None
    status: str                         # "success" | "failed"
    failure_reason: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class LoginHistoryResponse(BaseModel):
    """
    Paginated response for login history.
    """
    items: list[LoginHistoryItemResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class LockUserResponse(BaseModel):
    """
    Response schema after locking or unlocking a user account.
    """
    success: bool
    message: str
    user_id: uuid.UUID
    is_active: bool


class AnomalyItem(BaseModel):
    """
    A single detected anomaly event.
    """
    type: str           # BRUTE_FORCE | NEW_LOCATION | UNUSUAL_HOUR | MULTI_SESSION
    description: str
    severity: str       # LOW | MEDIUM | HIGH | CRITICAL
    detected_at: datetime


class AnomalyReportResponse(BaseModel):
    """
    Full anomaly report for a user account.
    """
    user_id: uuid.UUID
    risk_level: str                 # SAFE | LOW | MEDIUM | HIGH | CRITICAL
    anomalies: list[AnomalyItem]
    active_session_count: int
    failed_login_count_24h: int
    generated_at: datetime


class UserCreate(BaseModel):
    """
    Request payload for creating a new user account.
    """
    username: str = Field(..., min_length=3, max_length=50, description="Tên đăng nhập")
    email: str = Field(..., min_length=5, max_length=255, description="Địa chỉ email")
    password: str = Field(..., min_length=MIN_PASSWORD_LENGTH, max_length=100, description="Mật khẩu")
    full_name: str = Field(..., min_length=1, max_length=100, description="Họ và tên")
    phone: str | None = Field(default=None, max_length=20, description="Số điện thoại")
    bio: str | None = Field(default=None, description="Mô tả bản thân")
    title: str | None = Field(default=None, max_length=100, description="Chức danh")
    avatar_id: uuid.UUID | None = Field(default=None, description="ID ảnh đại diện")
    is_active: bool = Field(default=True, description="Trạng thái hoạt động")
    is_admin: bool = Field(default=False, description="Quyền quản trị viên")
    role: UserRole | None = Field(default=None, description="Vai trò người dùng")
    department_id: uuid.UUID | None = Field(default=None, description="ID Khoa/Đơn vị trực thuộc")
    can_manage_programs: bool = True
    article_category_ids: list[uuid.UUID] | None = None
    faculty_permissions: list[FacultyPermission] | None = None

    @model_validator(mode="after")
    def normalize_and_validate_role(self) -> "UserCreate":
        if self.role is None:
            self.role = "admin" if self.is_admin else "collaborator"
        self.is_admin = self.role in ("super_admin", "admin")
        if self.role == "faculty_admin" and self.department_id is None:
            raise ValueError("Tài khoản cấp Khoa (faculty_admin) bắt buộc phải chọn Khoa/Đơn vị trực thuộc")
        return self


class UserUpdate(BaseModel):
    """
    Request payload for updating an existing user account.
    """
    full_name: str | None = Field(default=None, min_length=1, max_length=100, description="Họ và tên")
    phone: str | None = Field(default=None, max_length=20, description="Số điện thoại")
    bio: str | None = Field(default=None, description="Mô tả bản thân")
    title: str | None = Field(default=None, max_length=100, description="Chức danh")
    avatar_id: uuid.UUID | None = Field(default=None, description="ID ảnh đại diện")
    is_active: bool | None = Field(default=None, description="Trạng thái hoạt động")
    is_admin: bool | None = Field(default=None, description="Quyền quản trị viên")
    role: UserRole | None = Field(default=None, description="Vai trò người dùng")
    department_id: uuid.UUID | None = Field(default=None, description="ID Khoa/Đơn vị trực thuộc")
    can_manage_programs: bool = True
    article_category_ids: list[uuid.UUID] | None = None
    faculty_permissions: list[FacultyPermission] | None = None
    password: str | None = Field(default=None, min_length=MIN_PASSWORD_LENGTH, max_length=100, description="Mật khẩu mới (nếu cấp lại)")


class UserDetailResponse(BaseModel):
    """
    Detailed response schema for a user account.
    """
    id: uuid.UUID
    username: str
    email: str
    phone: str | None
    full_name: str
    bio: str | None
    title: str | None
    avatar_id: uuid.UUID | None
    avatar: MediaItemResponse | None
    avatar_url: Optional[str] = None
    role: str = "collaborator"
    roles: list[str] = []
    department_id: uuid.UUID | None = None
    department_name: str | None = None
    can_manage_programs: bool = True
    article_category_ids: list[uuid.UUID] | None = None
    faculty_permissions: list[FacultyPermission] | None = None
    is_active: bool
    is_admin: bool
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="before")
    @classmethod
    def resolve_avatar_url(cls, data: Any) -> Any:
        from app.core.config import settings
        protocol = "https" if settings.MINIO_SECURE else "http"
        prefix = "/api/v1/portal/media/file/"
        minio_prefix = f"{protocol}://{settings.MINIO_ENDPOINT}/{settings.MINIO_BUCKET}/"

        def _clean_url(v: Optional[str]) -> Optional[str]:
            if not v or v == "http://example.com/avatar.jpg":
                return None
            if v.startswith("http://") or v.startswith("https://") or v.startswith("data:"):
                return v
            if v.startswith(prefix):
                v = v.replace(prefix, "")
            return f"{minio_prefix}{v}"

        if isinstance(data, dict):
            result = dict(data)
            avatar = result.get("avatar")
            if avatar and isinstance(avatar, dict) and avatar.get("object_key"):
                result["avatar_url"] = _clean_url(avatar["object_key"])
            elif result.get("avatar_url"):
                result["avatar_url"] = _clean_url(result["avatar_url"])
            role = _normalize_user_role(
                result.get("username"), result.get("role"), result.get("is_admin")
            )
            result["role"] = role
            result["roles"] = result.get("roles") or [role]
            result["is_admin"] = role in ("super_admin", "admin")
            if not result.get("department_name") and result.get("department") is not None:
                result["department_name"] = _extract_department_name(result.get("department"))
            return result

        if hasattr(data, "avatar") and data.avatar:
            data.avatar_url = _clean_url(data.avatar.object_key)
        elif hasattr(data, "avatar_url") and data.avatar_url:
            data.avatar_url = _clean_url(data.avatar_url)

        role = _normalize_user_role(
            getattr(data, "username", None),
            getattr(data, "role", None),
            getattr(data, "is_admin", False),
        )
        dept_name = getattr(data, "department_name", None)
        if not dept_name and getattr(data, "__dict__", {}).get("department") is not None:
            dept_name = _extract_department_name(getattr(data, "department", None))

        return {
            "id": data.id,
            "username": data.username,
            "email": data.email,
            "phone": getattr(data, "phone", None),
            "full_name": data.full_name,
            "bio": getattr(data, "bio", None),
            "title": getattr(data, "title", None),
            "avatar_id": getattr(data, "avatar_id", None),
            "avatar": getattr(data, "avatar", None),
            "avatar_url": getattr(data, "avatar_url", None),
            "role": role,
            "roles": [role],
            "department_id": getattr(data, "department_id", None),
            "department_name": dept_name,
            "can_manage_programs": getattr(data, "can_manage_programs", True),
            "article_category_ids": getattr(data, "article_category_ids", None),
            "faculty_permissions": getattr(data, "faculty_permissions", None),
            "is_active": data.is_active,
            "is_admin": role in ("super_admin", "admin"),
            "created_at": data.created_at,
            "updated_at": data.updated_at,
        }


# ─── Profile Management Schemas ──────────────────────────────────────────────

class ProfileUpdateRequest(BaseModel):
    """
    Request payload cho cập nhật hồ sơ cá nhân.
    Chỉ cho phép sửa thông tin cá nhân, KHÔNG cho đổi username/email/is_active.
    """
    full_name: str | None = Field(default=None, min_length=1, max_length=100, description="Họ và tên")
    phone: str | None = Field(default=None, max_length=20, description="Số điện thoại")
    bio: str | None = Field(default=None, description="Mô tả bản thân")
    title: str | None = Field(default=None, max_length=100, description="Chức danh")
    avatar_id: uuid.UUID | None = Field(default=None, description="ID ảnh đại diện từ media")


class ChangePasswordRequest(BaseModel):
    """
    Request payload cho đổi mật khẩu.
    """
    current_password: str = Field(..., min_length=1, description="Mật khẩu hiện tại")
    new_password: str = Field(..., min_length=MIN_PASSWORD_LENGTH, max_length=100, description="Mật khẩu mới")


class MyProfileResponse(BaseModel):
    """
    Response chi tiết cho hồ sơ cá nhân (dùng cho /admin/profile).
    Trả avatar_url đã resolve thay vì raw avatar object.
    """
    id: uuid.UUID
    username: str
    email: str
    phone: str | None = None
    full_name: str
    bio: str | None = None
    title: str | None = None
    avatar_url: str | None = None
    role: str = "collaborator"
    roles: list[str] = []
    department_id: uuid.UUID | None = None
    department_name: str | None = None
    is_active: bool
    is_admin: bool
    last_login: datetime | None = None
    created_at: datetime
    updated_at: datetime

