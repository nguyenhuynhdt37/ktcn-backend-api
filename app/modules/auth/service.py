import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.exceptions import (
    BadRequestException,
    ForbiddenException,
    NotFoundException,
    UnauthorizedException,
)
from app.core.security import create_access_token, hash_password, verify_password
from app.modules.auth.models import LoginHistory, RefreshToken, User
from app.modules.auth.schemas import (
    ActiveDeviceResponse,
    AnomalyReportResponse,
    LockUserResponse,
    LoginHistoryItemResponse,
    LoginHistoryResponse,
    ProfileUpdateRequest,
    Token,
    UserCreate,
    UserLogin,
    UserSessionResponse,
    UserUpdate,
)
from app.modules.category.models import Category

# Khoảng thời gian một refresh token vừa được đổi vẫn dùng lại được.
REFRESH_REUSE_GRACE = timedelta(seconds=30)


@lru_cache(maxsize=1)
def _absent_user_hash() -> str:
    return hash_password(uuid.uuid4().hex)


def hash_token(token: str) -> str:
    """Hash token before storing in database for security"""
    return hashlib.sha256(token.encode()).hexdigest()


def ensure_can_manage_user(target: User, actor: Any) -> None:
    if (
        (getattr(target, "username", None) == "superadmin" or getattr(target, "role", None) == "super_admin")
        and actor.role != "super_admin"
    ):
        raise ForbiddenException("Chỉ Super Admin được quản lý tài khoản Super Admin")


class AuthService:

    async def authenticate(
        self, db: AsyncSession, credentials: UserLogin, ip_address: str, user_agent: str | None
    ) -> tuple[Token, str]:
        stmt = select(User).where(User.username == credentials.username)
        result = await db.execute(stmt)
        user = result.scalar_one_or_none()

        # Luôn so mật khẩu, kể cả khi không có tài khoản: nếu không, thời gian phản hồi
        # cho biết tên đăng nhập nào có thật.
        password_hash = user.password_hash if user else _absent_user_hash()
        if not verify_password(credentials.password, password_hash) or not user:
            if user:
                await self._log_login_attempt(db, user.id, ip_address, user_agent, "failed", "Sai mật khẩu")
                await db.commit()
            raise UnauthorizedException(
                message="Tên đăng nhập hoặc mật khẩu không chính xác",
                error_code="INVALID_CREDENTIALS"
            )

        if not user.is_active or user.deleted_at is not None:
            await self._log_login_attempt(db, user.id, ip_address, user_agent, "failed", "Tài khoản bị khóa")
            await db.commit()
            raise ForbiddenException(
                message="Tài khoản đã bị vô hiệu hóa",
                error_code="ACCOUNT_DISABLED"
            )

        # Update last login time
        user.last_login = datetime.now(UTC)

        # Log successful login
        await self._log_login_attempt(db, user.id, ip_address, user_agent, "success")

        # Generate tokens
        access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        access_token = create_access_token(
            subject=str(user.id), expires_delta=access_token_expires
        )

        refresh_token = str(uuid.uuid4())
        refresh_token_expires = datetime.now(UTC) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

        new_rt = RefreshToken(
            user_id=user.id,
            token_hash=hash_token(refresh_token),
            expires_at=refresh_token_expires,
            ip_address=ip_address,
            user_agent=user_agent
        )
        db.add(new_rt)
        await db.commit()

        return Token(access_token=access_token), refresh_token

    async def issue_session(
        self, db: AsyncSession, user_id: uuid.UUID, ip_address: str, user_agent: str | None
    ) -> tuple[Token, str]:
        """
        Thu hồi mọi refresh token cũ và cấp một phiên mới cho thiết bị hiện tại.
        Dùng sau khi đổi mật khẩu để người dùng không bị văng khỏi phiên đang dùng.
        """
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.is_revoked == False)
            .values(is_revoked=True)
        )
        access_token = create_access_token(
            subject=str(user_id),
            expires_delta=timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
        )
        refresh_token = str(uuid.uuid4())
        db.add(RefreshToken(
            user_id=user_id,
            token_hash=hash_token(refresh_token),
            expires_at=datetime.now(UTC) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
            ip_address=ip_address,
            user_agent=user_agent,
        ))
        await db.commit()
        return Token(access_token=access_token), refresh_token

    async def _log_login_attempt(
        self, db: AsyncSession, user_id: uuid.UUID, ip_address: str, user_agent: str | None, status: str, reason: str | None = None
    ):
        log = LoginHistory(
            user_id=user_id,
            ip_address=ip_address,
            user_agent=user_agent,
            status=status,
            failure_reason=reason
        )
        db.add(log)

    async def rotate_refresh_token(
        self, db: AsyncSession, raw_refresh_token: str, ip_address: str, user_agent: str | None
    ) -> tuple[Token, str]:
        token_hash = hash_token(raw_refresh_token)

        stmt = (
            select(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .with_for_update()
        )
        result = await db.execute(stmt)
        rt = result.scalar_one_or_none()

        if not rt:
            raise UnauthorizedException(message="Token làm mới không tồn tại", error_code="INVALID_REFRESH_TOKEN")

        if rt.is_revoked and not await self._was_just_rotated(db, rt):
            await self.logout_all(db, rt.user_id)
            raise UnauthorizedException(message="Token đã bị thu hồi", error_code="REVOKED_TOKEN")

        if rt.expires_at < datetime.now(UTC):
            raise UnauthorizedException(message="Token làm mới đã hết hạn", error_code="EXPIRED_REFRESH_TOKEN")

        rt.is_revoked = True

        user_stmt = select(User).where(User.id == rt.user_id)
        user_result = await db.execute(user_stmt)
        user = user_result.scalar_one_or_none()

        if not user or not user.is_active or user.deleted_at is not None:
            raise UnauthorizedException(message="Người dùng không hợp lệ", error_code="INVALID_USER")

        access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        access_token = create_access_token(
            subject=str(user.id), expires_delta=access_token_expires
        )

        new_raw_refresh_token = str(uuid.uuid4())
        refresh_token_expires = datetime.now(UTC) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

        new_rt = RefreshToken(
            user_id=user.id,
            token_hash=hash_token(new_raw_refresh_token),
            expires_at=refresh_token_expires,
            ip_address=ip_address,
            user_agent=user_agent,
            parent_token_id=rt.id
        )
        db.add(new_rt)
        await db.commit()

        return Token(access_token=access_token), new_raw_refresh_token

    async def _was_just_rotated(self, db: AsyncSession, token: RefreshToken) -> bool:
        """
        Token vừa được đổi và phiên mới vẫn còn hiệu lực. Xảy ra khi hai tab cùng làm mới,
        hoặc khi trang bị tải lại trước lúc trình duyệt nhận cookie mới.
        """
        result = await db.execute(
            select(RefreshToken.created_at, RefreshToken.is_revoked)
            .where(RefreshToken.parent_token_id == token.id)
        )
        children = result.all()
        if all(child.is_revoked for child in children):
            return False
        # Tính từ lần đổi đầu tiên để không gia hạn mãi được.
        rotated_at = min(child.created_at for child in children)
        return datetime.now(UTC) - rotated_at <= REFRESH_REUSE_GRACE

    async def logout(self, db: AsyncSession, raw_refresh_token: str):
        token_hash = hash_token(raw_refresh_token)
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        result = await db.execute(stmt)
        rt = result.scalar_one_or_none()

        if rt and not rt.is_revoked:
            rt.is_revoked = True
            await db.commit()

    async def logout_all(self, db: AsyncSession, user_id: uuid.UUID):
        stmt = select(RefreshToken).where(
            RefreshToken.user_id == user_id,
            RefreshToken.is_revoked == False
        )
        result = await db.execute(stmt)
        tokens = result.scalars().all()
        for token in tokens:
            token.is_revoked = True
        await db.commit()

    async def list_active_devices(self, db: AsyncSession, user_id: uuid.UUID, current_token_hash: str | None = None) -> list[ActiveDeviceResponse]:
        stmt = select(RefreshToken).where(
            RefreshToken.user_id == user_id,
            RefreshToken.is_revoked == False,
            RefreshToken.expires_at > datetime.now(UTC)
        ).order_by(desc(RefreshToken.created_at))

        result = await db.execute(stmt)
        tokens = result.scalars().all()

        return [
            ActiveDeviceResponse(
                id=t.id,
                ip_address=t.ip_address,
                user_agent=t.user_agent,
                created_at=t.created_at,
                expires_at=t.expires_at,
                is_current=(t.token_hash == current_token_hash) if current_token_hash else False
            )
            for t in tokens
        ]

    async def revoke_device(self, db: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID):
        stmt = select(RefreshToken).where(
            RefreshToken.id == device_id,
            RefreshToken.user_id == user_id
        )
        result = await db.execute(stmt)
        token = result.scalar_one_or_none()

        if not token:
            raise NotFoundException(message="Không tìm thấy thiết bị")

        token.is_revoked = True
        await db.commit()

    async def _resolve_department_names(
        self, db: AsyncSession, dept_ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        if not dept_ids:
            return {}
        from app.modules.auth.schemas import _extract_department_name
        from app.modules.department.models import Department

        res = await db.execute(
            select(Department).where(
                Department.id.in_(dept_ids), Department.deleted_at.is_(None)
            )
        )
        scalars = getattr(res, "scalars", None)
        if not callable(scalars):
            return {}
        out: dict[uuid.UUID, str] = {}
        for d in scalars().all():
            name = _extract_department_name(d)
            if name:
                out[d.id] = name
        return out

    async def _attach_department_name(self, db: AsyncSession, user: Any) -> Any:
        dept_id = getattr(user, "department_id", None)
        if dept_id is not None:
            names = await self._resolve_department_names(db, {dept_id})
            user.department_name = names.get(dept_id)
        else:
            user.department_name = None
        return user

    async def _validate_department(self, db: AsyncSession, department_id: uuid.UUID) -> None:
        from app.modules.department.models import Department

        stmt = select(Department.id).where(
            Department.id == department_id,
            Department.deleted_at.is_(None),
            Department.is_active.is_(True),
        )
        if not (await db.execute(stmt)).scalar_one_or_none():
            raise BadRequestException("Khoa/Đơn vị trực thuộc không tồn tại hoặc đã ngừng hoạt động")

    async def get_users_page(
        self,
        db: AsyncSession,
        page: int,
        page_size: int,
        search: str | None = None,
        is_active: bool | None = None,
        is_deleted: bool = False,
        search_contact: bool = True,
        role: str | None = None,
        department_id: uuid.UUID | None = None,
    ):
        opts = (selectinload(User.avatar),)
        if is_deleted:
            query = select(User).where(User.deleted_at != None).options(*opts)
        else:
            query = select(User).where(User.deleted_at == None).options(*opts)

        if search:
            condition = User.username.ilike(f"%{search}%") | User.full_name.ilike(f"%{search}%")
            if search_contact:
                condition = condition | User.email.ilike(f"%{search}%")
            query = query.where(condition)

        if is_active is not None:
            query = query.where(User.is_active == is_active)

        if role:
            if role == "super_admin":
                query = query.where((User.role == "super_admin") | (User.username == "superadmin"))
            else:
                query = query.where(User.role == role, User.username != "superadmin")

        if department_id is not None:
            query = query.where(User.department_id == department_id)

        count_query = select(func.count()).select_from(query.subquery())
        total = await db.scalar(count_query)

        query = query.order_by(desc(User.created_at)).offset((page - 1) * page_size).limit(page_size)
        result = await db.execute(query)
        items = result.scalars().all()
        dept_ids = {u.department_id for u in items if getattr(u, "department_id", None)}
        dept_names = await self._resolve_department_names(db, dept_ids)
        for u in items:
            u.department_name = (
                dept_names.get(u.department_id) if getattr(u, "department_id", None) else None
            )

        total_pages = (total + page_size - 1) // page_size
        return items, total, total_pages

    async def _validate_article_categories(
        self, db: AsyncSession, category_ids: list[uuid.UUID] | None
    ) -> list[uuid.UUID] | None:
        if not category_ids:
            return category_ids
        distinct_ids = list(dict.fromkeys(category_ids))
        available_ids = await db.scalars(
            select(Category.id).where(
                Category.id.in_(distinct_ids), Category.deleted_at.is_(None)
            )
        )
        if set(available_ids) != set(distinct_ids):
            raise BadRequestException("Danh mục được phân quyền không tồn tại hoặc đã bị xóa.")
        return distinct_ids

    async def create_user(self, db: AsyncSession, payload: UserCreate, current_user):
        stmt = select(User).where((User.username == payload.username) | (User.email == payload.email))
        result = await db.execute(stmt)
        if result.scalars().first():
            raise BadRequestException("Username hoặc email đã tồn tại")

        caller_role = getattr(current_user, "role", "admin")
        target_role = "super_admin" if payload.username == "superadmin" else (payload.role or ("admin" if payload.is_admin else "collaborator"))
        if target_role == "super_admin" and caller_role != "super_admin":
            raise ForbiddenException("Chỉ Super Admin mới có quyền tạo tài khoản Super Admin")

        if target_role == "faculty_admin" and payload.department_id is None:
            raise BadRequestException("Tài khoản cấp Khoa bắt buộc phải chọn Khoa/Đơn vị trực thuộc")

        target_dept_id = None if target_role in ("super_admin", "admin") else payload.department_id
        if target_dept_id is not None:
            await self._validate_department(db, target_dept_id)

        article_category_ids = (
            await self._validate_article_categories(db, payload.article_category_ids)
            if target_role == "faculty_admin"
            else None
        )
        user = User(
            username=payload.username,
            email=payload.email,
            password_hash=hash_password(payload.password),
            full_name=payload.full_name,
            phone=payload.phone,
            bio=payload.bio,
            title=payload.title,
            avatar_id=payload.avatar_id,
            is_active=payload.is_active,
            role=target_role,
            is_admin=target_role in ("super_admin", "admin"),
            department_id=target_dept_id,
            can_manage_programs=payload.can_manage_programs if target_role == "faculty_admin" else True,
            article_category_ids=article_category_ids,
            faculty_permissions=payload.faculty_permissions if target_role == "faculty_admin" else None,
        )
        db.add(user)
        await db.commit()
        if isinstance(user, User):
            await db.refresh(user, ["avatar"])
            await self._attach_department_name(db, user)
        return user

    async def update_user(self, db: AsyncSession, user_id: uuid.UUID, payload: UserUpdate, current_user):
        stmt = select(User).where(User.id == user_id).options(selectinload(User.avatar))
        result = await db.execute(stmt)
        user = result.scalar_one_or_none()
        if not user:
            raise NotFoundException("User không tồn tại")

        update_data = payload.model_dump(exclude_unset=True)

        # Bảo mật: Nếu không phải admin thì không được phép thay đổi quyền hạn hoặc trạng thái
        if not current_user.is_admin:
            update_data.pop("is_admin", None)
            update_data.pop("is_active", None)
            update_data.pop("role", None)
            update_data.pop("department_id", None)
            update_data.pop("can_manage_programs", None)
            update_data.pop("article_category_ids", None)
            update_data.pop("faculty_permissions", None)
        else:
            caller_role = getattr(current_user, "role", "admin")
            current_username = getattr(user, "username", None)
            current_role = getattr(user, "role", "collaborator")
            current_dept_id = getattr(user, "department_id", None)
            ensure_can_manage_user(user, current_user)
            if update_data.get("role") == "super_admin" and caller_role != "super_admin":
                raise ForbiddenException("Chỉ Super Admin mới có quyền thay đổi tài khoản Super Admin")

            if "role" in update_data and update_data["role"] is not None:
                target_role = update_data["role"]
            elif "is_admin" in update_data and update_data["is_admin"] is not None:
                target_role = "admin" if update_data["is_admin"] else (
                    "collaborator" if current_role in ("admin", "super_admin") else current_role
                )
            else:
                target_role = current_role

            if current_username == "superadmin":
                target_role = "super_admin"

            if target_role in ("super_admin", "admin"):
                target_dept_id = None
            elif "department_id" in update_data:
                target_dept_id = update_data["department_id"]
            else:
                target_dept_id = current_dept_id

            if target_role == "faculty_admin" and target_dept_id is None:
                raise BadRequestException("Tài khoản cấp Khoa bắt buộc phải chọn Khoa/Đơn vị trực thuộc")

            if target_dept_id is not None:
                await self._validate_department(db, target_dept_id)

            update_data["role"] = target_role
            update_data["is_admin"] = target_role in ("super_admin", "admin")
            update_data["department_id"] = target_dept_id
            if target_role == "faculty_admin":
                if "article_category_ids" in update_data:
                    update_data["article_category_ids"] = await self._validate_article_categories(
                        db, update_data["article_category_ids"]
                    )
            elif current_role == "faculty_admin":
                update_data["can_manage_programs"] = True
                update_data["article_category_ids"] = None
                update_data["faculty_permissions"] = None
            else:
                update_data.pop("can_manage_programs", None)
                update_data.pop("article_category_ids", None)
                update_data.pop("faculty_permissions", None)

        # Xử lý cấp lại mật khẩu: chỉ Admin. Người dùng thường phải đổi qua
        # /admin/profile/password (bắt buộc nhập đúng mật khẩu hiện tại).
        avatar_id = update_data.get("avatar_id")
        if avatar_id is not None and avatar_id != user.avatar_id:
            from app.modules.media.service import MediaService

            await MediaService().validate_avatar(db, avatar_id, current_user.id, current_user.is_admin)

        password = update_data.pop("password", None)
        if password is not None:
            if not current_user.is_admin:
                raise ForbiddenException(
                    message="Vui lòng dùng chức năng đổi mật khẩu trong hồ sơ cá nhân (cần nhập mật khẩu hiện tại)",
                    error_code="CURRENT_PASSWORD_REQUIRED",
                )
            user.password_hash = hash_password(password)
            # Vô hiệu hoá mọi phiên/tokens đã cấp trước thời điểm cấp lại mật khẩu
            user.password_changed_at = datetime.now(UTC)
            await db.execute(
                update(RefreshToken)
                .where(RefreshToken.user_id == user.id, RefreshToken.is_revoked == False)
                .values(is_revoked=True)
            )

        for key, value in update_data.items():
            setattr(user, key, value)

        await db.commit()
        if isinstance(user, User):
            await db.refresh(user, ["avatar"])
            await self._attach_department_name(db, user)
        return user

    async def get_user_detail(self, db: AsyncSession, user_id: uuid.UUID):
        stmt = select(User).where(User.id == user_id).options(selectinload(User.avatar))
        result = await db.execute(stmt)
        user = result.scalar_one_or_none()
        if not user:
            raise NotFoundException("User không tồn tại")
        if isinstance(user, User):
            await self._attach_department_name(db, user)
        return user

    async def delete_user(self, db: AsyncSession, user_id: uuid.UUID, current_user):
        user = await self.get_user_detail(db, user_id)
        ensure_can_manage_user(user, current_user)
        if getattr(user, "id", None) == getattr(current_user, "id", None):
            raise BadRequestException("Không thể tự xóa tài khoản đang đăng nhập")
        user.deleted_at = datetime.now(UTC)
        user.is_active = False
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.is_revoked.is_(False))
            .values(is_revoked=True)
        )
        await db.commit()

    async def restore_user(self, db: AsyncSession, user_id: uuid.UUID, current_user) -> User:
        stmt = select(User).where(User.id == user_id).options(selectinload(User.avatar))
        result = await db.execute(stmt)
        user = result.scalar_one_or_none()
        if not user:
            raise NotFoundException("User không tồn tại")

        ensure_can_manage_user(user, current_user)
        if user.deleted_at is None:
            raise BadRequestException("Tài khoản không ở trạng thái bị xóa mềm")

        user.deleted_at = None
        user.is_active = True
        await db.commit()
        if isinstance(user, User):
            await db.refresh(user, ["avatar"])
            await self._attach_department_name(db, user)
        return user

    async def check_email_exists(self, db: AsyncSession, email: str) -> bool:
        stmt = select(func.count(User.id)).where(User.email == email, User.deleted_at == None)
        result = await db.execute(stmt)
        return result.scalar() > 0

    async def check_username_exists(self, db: AsyncSession, username: str) -> bool:
        stmt = select(func.count(User.id)).where(User.username == username, User.deleted_at == None)
        result = await db.execute(stmt)
        return result.scalar() > 0

    async def get_user_sessions(self, db: AsyncSession, user_id: uuid.UUID) -> list[UserSessionResponse]:
        stmt = select(RefreshToken).where(
            RefreshToken.user_id == user_id
        ).order_by(desc(RefreshToken.created_at))
        result = await db.execute(stmt)
        return [
            UserSessionResponse(
                id=t.id,
                ip_address=t.ip_address,
                user_agent=t.user_agent,
                created_at=t.created_at,
                expires_at=t.expires_at,
                is_revoked=t.is_revoked
            ) for t in result.scalars().all()
        ]

    async def get_login_history(
        self, db: AsyncSession, user_id: uuid.UUID, page: int, page_size: int, status: str | None
    ) -> LoginHistoryResponse:
        query = select(LoginHistory).where(LoginHistory.user_id == user_id)
        if status:
            query = query.where(LoginHistory.status == status)

        count_query = select(func.count()).select_from(query.subquery())
        total = await db.scalar(count_query)

        query = query.order_by(desc(LoginHistory.created_at)).offset((page - 1) * page_size).limit(page_size)
        result = await db.execute(query)
        items = result.scalars().all()

        total_pages = (total + page_size - 1) // page_size
        return LoginHistoryResponse(
            items=[LoginHistoryItemResponse.model_validate(i) for i in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages
        )

    async def revoke_user_session(self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID):
        stmt = select(RefreshToken).where(RefreshToken.id == session_id, RefreshToken.user_id == user_id)
        result = await db.execute(stmt)
        token = result.scalar_one_or_none()
        if not token:
            raise NotFoundException("Session không tồn tại")
        token.is_revoked = True
        await db.commit()

    async def revoke_all_user_sessions(self, db: AsyncSession, user_id: uuid.UUID) -> int:
        stmt = select(RefreshToken).where(RefreshToken.user_id == user_id, RefreshToken.is_revoked == False)
        result = await db.execute(stmt)
        tokens = result.scalars().all()
        for t in tokens:
            t.is_revoked = True
        await db.commit()
        return len(tokens)

    async def lock_user(self, db: AsyncSession, user_id: uuid.UUID) -> LockUserResponse:
        user = await self.get_user_detail(db, user_id)
        user.is_active = False
        await self.revoke_all_user_sessions(db, user_id)
        await db.commit()
        return LockUserResponse(success=True, message="Đã khóa tài khoản", user_id=user_id, is_active=False)

    async def unlock_user(self, db: AsyncSession, user_id: uuid.UUID) -> LockUserResponse:
        user = await self.get_user_detail(db, user_id)
        if user.deleted_at is not None:
            raise BadRequestException("Không thể mở khóa tài khoản đã bị xóa")
        user.is_active = True
        await db.commit()
        return LockUserResponse(success=True, message="Đã mở khóa tài khoản", user_id=user_id, is_active=True)

    async def get_anomaly_report(self, db: AsyncSession, user_id: uuid.UUID) -> AnomalyReportResponse:
        return AnomalyReportResponse(
            user_id=user_id,
            risk_level="SAFE",
            anomalies=[],
            active_session_count=0,
            failed_login_count_24h=0,
            generated_at=datetime.now(UTC)
        )

    # ─── Profile Management ──────────────────────────────────────────────────

    async def get_my_profile(self, db: AsyncSession, user_id: uuid.UUID) -> User:
        """
        Lấy thông tin hồ sơ chi tiết của user hiện tại (bao gồm avatar relation).
        """
        stmt = select(User).where(User.id == user_id).options(selectinload(User.avatar))
        result = await db.execute(stmt)
        user = result.scalar_one_or_none()
        if not user:
            raise NotFoundException("Không tìm thấy người dùng")
        if isinstance(user, User):
            await self._attach_department_name(db, user)
        return user

    async def update_my_profile(
        self, db: AsyncSession, user_id: uuid.UUID, payload: ProfileUpdateRequest
    ) -> User:
        """
        Cập nhật thông tin cá nhân. Chỉ cho phép sửa: full_name, phone, bio, title, avatar_id.
        KHÔNG cho phép đổi username, email, is_active.
        """
        stmt = select(User).where(User.id == user_id).options(selectinload(User.avatar))
        result = await db.execute(stmt)
        user = result.scalar_one_or_none()
        if not user:
            raise NotFoundException("Không tìm thấy người dùng")

        update_data = payload.model_dump(exclude_unset=True)
        avatar_id = update_data.get("avatar_id")
        if avatar_id is not None and avatar_id != user.avatar_id:
            from app.modules.auth.schemas import _normalize_user_role
            from app.modules.media.service import MediaService

            role = _normalize_user_role(user.username, user.role, user.is_admin)
            await MediaService().validate_avatar(db, avatar_id, user.id, role in ("admin", "super_admin"))
        for key, value in update_data.items():
            setattr(user, key, value)

        await db.commit()
        if isinstance(user, User):
            await db.refresh(user, ["avatar"])
            await self._attach_department_name(db, user)
        return user

    async def change_password(
        self, db: AsyncSession, user_id: uuid.UUID, current_password: str, new_password: str
    ) -> None:
        """
        Đổi mật khẩu: xác minh mật khẩu cũ, hash và lưu mật khẩu mới.
        Cập nhật password_changed_at.
        """
        stmt = select(User).where(User.id == user_id)
        result = await db.execute(stmt)
        user = result.scalar_one_or_none()
        if not user:
            raise NotFoundException("Không tìm thấy người dùng")

        if not verify_password(current_password, user.password_hash):
            raise BadRequestException("Mật khẩu hiện tại không chính xác")

        if current_password == new_password:
            raise BadRequestException("Mật khẩu mới không được trùng với mật khẩu hiện tại")

        user.password_hash = hash_password(new_password)
        user.password_changed_at = datetime.now(UTC)
        await db.commit()
