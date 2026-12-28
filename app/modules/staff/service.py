import re
import unicodedata
import uuid
from datetime import UTC, datetime
from typing import Optional, Tuple
from sqlalchemy import select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.core.exceptions import BadRequestException, NotFoundException
from app.modules.staff.models import Staff, StaffTranslation
from app.modules.staff.schemas import StaffCreate, StaffUpdate
from app.modules.language.models import Language
from app.modules.department.models import Department
from app.modules.position.models import Position, PositionTranslation
from app.modules.academic_title.models import AcademicTitle
from app.modules.degree.models import Degree


class StaffService:
    def normalize_full_name(self, text: str) -> str:
        normalized = unicodedata.normalize("NFD", text.strip().lower())
        ascii_name = "".join(char for char in normalized if unicodedata.category(char) != "Mn")
        ascii_name = ascii_name.replace("đ", "d")
        return " ".join(ascii_name.split())

    def slugify(self, text: str) -> str:
        unicode_map = {
            'a': 'áàảãạăắằẳẵặâấầẩẫậ',
            'd': 'đ',
            'e': 'éèẻẽẹêếềểễệ',
            'i': 'íìỉĩị',
            'o': 'óòỏõọôốồổỗộơớờởỡợ',
            'u': 'úùủũụưứừửữự',
            'y': 'ýỳỷỹỵ',
            'A': 'ÁÀẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬ',
            'D': 'Đ',
            'E': 'ÉÈẺẼẸÊẾỀỂỄỆ',
            'I': 'ÍÌÌỈĨỊ',
            'O': 'ÓÒỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢ',
            'U': 'ÚÙỦŨỤƯỨỪỬỮỰ',
            'Y': 'ÝỲỶỸỴ'
        }
        text = text.strip()
        for english, vietnamese in unicode_map.items():
            for char in vietnamese:
                text = text.replace(char, english)
        text = text.lower()
        text = re.sub(r'[^\w\s-]', '', text)
        text = re.sub(r'[\s_-]+', '-', text)
        return text

    async def get_language_map(self, db: AsyncSession) -> dict[str, uuid.UUID]:
        stmt = select(Language).where(Language.is_active == True)
        result = await db.execute(stmt)
        return {lang.code: lang.id for lang in result.scalars().all()}

    def _apply_translation(self, staff: Staff, lang: str = "vi") -> Staff:
        """Gán các thuộc tính động (academic_title, degree, biography, research_interests) dựa trên ngôn ngữ."""
        matched = None
        for t in staff.translations:
            if t.language.code == lang:
                matched = t
                break
        if not matched and lang != "vi":
            for t in staff.translations:
                if t.language.code == "vi":
                    matched = t
                    break
        if not matched and staff.translations:
            matched = staff.translations[0]

        # Dịch động AcademicTitle
        academic_title_resolved = None
        if staff.academic_title:
            t_matched = None
            for t in staff.academic_title.translations:
                if t.language.code == lang:
                    t_matched = t
                    break
            if not t_matched:
                for t in staff.academic_title.translations:
                    if t.language.is_default:
                        t_matched = t
                        break
            if t_matched:
                academic_title_resolved = t_matched.name
        staff.academic_title_resolved = academic_title_resolved

        # Dịch động Degree
        degree_resolved = None
        if staff.degree:
            d_matched = None
            for d in staff.degree.translations:
                if d.language.code == lang:
                    d_matched = d
                    break
            if not d_matched:
                for d in staff.degree.translations:
                    if d.language.is_default:
                        d_matched = d
                        break
            if d_matched:
                degree_resolved = d_matched.name
        staff.degree_resolved = degree_resolved
        staff.biography = matched.biography if matched else None
        staff.research_interests = matched.research_interests if matched else None

        # Resolve relation translation if loaded
        if staff.department:
            dept_matched = None
            for dt in staff.department.translations:
                if dt.language.code == lang:
                    dept_matched = dt
                    break
            if not dept_matched and lang != "vi":
                for dt in staff.department.translations:
                    if dt.language.code == "vi":
                        dept_matched = dt
                        break
            staff.department.name = dept_matched.name if dept_matched else ""
            staff.department.slug = dept_matched.slug if dept_matched else ""
            staff.department.description = dept_matched.description if dept_matched else None

        if staff.position:
            pos_matched = None
            for pt in staff.position.translations:
                if pt.language.code == lang:
                    pos_matched = pt
                    break
            if not pos_matched and lang != "vi":
                for pt in staff.position.translations:
                    if pt.language.code == "vi":
                        pos_matched = pt
                        break
            staff.position.name = pos_matched.name if pos_matched else ""
            staff.position.description = pos_matched.description if pos_matched else None

        return staff

    async def _staffs_in_display_order(self, db: AsyncSession, department_id: uuid.UUID) -> list[Staff]:
        """Cán bộ của một đơn vị theo đúng thứ tự mà danh sách đang hiển thị (đã khóa để sắp xếp)."""
        result = await db.execute(
            select(Staff)
            .where(Staff.deleted_at.is_(None), Staff.department_id == department_id)
            .order_by(Staff.sort_order.asc(), Staff.created_at.desc())
            .with_for_update()
        )
        return list(result.scalars().all())

    @staticmethod
    def _renumber(staffs: list[Staff]) -> None:
        """Đánh lại sort_order liên tục từ 0 theo thứ tự của danh sách."""
        for index, staff in enumerate(staffs):
            if staff.sort_order != index:
                staff.sort_order = index

    async def list_staffs(
        self,
        db: AsyncSession,
        search: Optional[str] = None,
        department_id: Optional[uuid.UUID] = None,
        allowed_department_ids: Optional[set[uuid.UUID]] = None,
        position_id: Optional[uuid.UUID] = None,
        academic_title_id: Optional[uuid.UUID] = None,
        degree_id: Optional[uuid.UUID] = None,
        is_active: Optional[bool] = None,
        profile_status: Optional[str] = None,
        is_visible: Optional[bool] = None,
        sort_by: str = "sort_order",
        order: str = "asc",
        page: int = 1,
        page_size: int = 10,
        lang: str = "vi",
        position_name_like: Optional[str] = None,
    ) -> Tuple[list[Staff], int]:
        stmt = (
            select(Staff)
            .where(Staff.deleted_at.is_(None))
            .options(
                selectinload(Staff.department).selectinload(Department.translations),
                selectinload(Staff.position).selectinload(Position.translations),
                selectinload(Staff.academic_title).selectinload(AcademicTitle.translations),
                selectinload(Staff.degree).selectinload(Degree.translations)
            )
        )

        if allowed_department_ids is not None:
            if not allowed_department_ids:
                return [], 0
            stmt = stmt.where(Staff.department_id.in_(allowed_department_ids))

        if is_active is not None:
            stmt = stmt.where(Staff.is_active == is_active)
        if profile_status is not None:
            stmt = stmt.where(Staff.profile_status == profile_status)
        if is_visible is not None:
            stmt = stmt.where(Staff.is_visible == is_visible)
        if department_id is not None:
            stmt = stmt.where(Staff.department_id == department_id)
        if position_id is not None:
            stmt = stmt.where(Staff.position_id == position_id)
        if position_name_like:
            # Lọc theo tên chức vụ (mọi ngôn ngữ), không phụ thuộc đơn vị chủ quản.
            stmt = stmt.where(
                Staff.position_id.in_(
                    select(PositionTranslation.position_id).where(
                        PositionTranslation.name.ilike(f"%{position_name_like}%")
                    )
                )
            )
        if academic_title_id is not None:
            stmt = stmt.where(Staff.academic_title_id == academic_title_id)
        if degree_id is not None:
            stmt = stmt.where(Staff.degree_id == degree_id)

        if search:
            # EXISTS thay cho JOIN + DISTINCT: PostgreSQL không cho DISTINCT đi cùng
            # sắp xếp theo cột của bảng Department.
            stmt = stmt.where(
                or_(
                    Staff.full_name.ilike(f"%{search}%"),
                    Staff.english_name.ilike(f"%{search}%"),
                    Staff.email.ilike(f"%{search}%"),
                    Staff.translations.any(
                        or_(
                            StaffTranslation.biography.ilike(f"%{search}%"),
                            StaffTranslation.research_interests.ilike(f"%{search}%"),
                        )
                    ),
                )
            )

        # Count total
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = await db.execute(count_stmt)
        total_count = total.scalar() or 0

        # Sort & Pagination
        if sort_by == "sort_order":
            stmt = stmt.join(Department, Staff.department_id == Department.id, isouter=True)
            if order == "desc":
                stmt = stmt.order_by(Department.sort_order.desc(), Staff.sort_order.desc(), Staff.created_at.desc())
            else:
                stmt = stmt.order_by(Department.sort_order.asc(), Staff.sort_order.asc(), Staff.created_at.desc())
        else:
            sort_attr = getattr(Staff, sort_by, Staff.sort_order)
            if order == "desc":
                stmt = stmt.order_by(sort_attr.desc())
            else:
                stmt = stmt.order_by(sort_attr.asc())

        offset = (page - 1) * page_size
        stmt = stmt.offset(offset).limit(page_size)

        result = await db.execute(stmt)
        staffs = result.scalars().all()

        for s in staffs:
            self._apply_translation(s, lang=lang)

        return list(staffs), total_count

    async def get_staff(self, db: AsyncSession, staff_id: uuid.UUID, lang: str = "vi") -> Staff:
        stmt = (
            select(Staff)
            .where(Staff.id == staff_id, Staff.deleted_at.is_(None))
            .options(
                selectinload(Staff.department).selectinload(Department.translations),
                selectinload(Staff.position).selectinload(Position.translations),
                selectinload(Staff.academic_title).selectinload(AcademicTitle.translations),
                selectinload(Staff.degree).selectinload(Degree.translations)
            )
        )
        result = await db.execute(stmt)
        staff = result.scalar_one_or_none()
        if not staff:
            raise NotFoundException("Không tìm thấy giảng viên")
        self._apply_translation(staff, lang=lang)
        return staff

    async def get_staff_by_slug(self, db: AsyncSession, slug: str, lang: str = "vi") -> Staff:
        stmt = (
            select(Staff)
            .where(Staff.slug == slug, Staff.deleted_at.is_(None))
            .options(
                selectinload(Staff.department).selectinload(Department.translations),
                selectinload(Staff.position).selectinload(Position.translations),
                selectinload(Staff.academic_title).selectinload(AcademicTitle.translations),
                selectinload(Staff.degree).selectinload(Degree.translations)
            )
        )
        result = await db.execute(stmt)
        staff = result.scalar_one_or_none()
        if not staff:
            raise NotFoundException("Không tìm thấy giảng viên")
        self._apply_translation(staff, lang=lang)
        return staff

    async def create_staff(self, db: AsyncSession, data: StaffCreate) -> Staff:
        lang_map = await self.get_language_map(db)

        # Validate department & position
        dept = await db.get(Department, data.department_id)
        if not dept or dept.deleted_at is not None:
            raise BadRequestException("Bộ môn được chọn không hợp lệ")

        pos = await db.get(Position, data.position_id)
        if not pos or pos.deleted_at is not None:
            raise BadRequestException("Chức vụ được chọn không hợp lệ")

        # Validate academic_title & degree if provided
        if data.academic_title_id:
            title = await db.get(AcademicTitle, data.academic_title_id)
            if not title or title.deleted_at is not None:
                raise BadRequestException("Học hàm được chọn không hợp lệ")

        if data.degree_id:
            deg = await db.get(Degree, data.degree_id)
            if not deg or deg.deleted_at is not None:
                raise BadRequestException("Học vị được chọn không hợp lệ")

        normalized_full_name = self.normalize_full_name(data.full_name)
        if data.date_of_birth:
            duplicate = await db.execute(
                select(Staff).where(
                    Staff.normalized_full_name == normalized_full_name,
                    Staff.date_of_birth == data.date_of_birth,
                    Staff.department_id == data.department_id,
                    Staff.deleted_at.is_(None),
                )
            )
            if duplicate.scalar_one_or_none():
                raise BadRequestException("Hồ sơ nhân sự này đã tồn tại trong đơn vị")

        # Sinh unique slug cho Staff từ full_name
        base_slug = self.slugify(data.full_name)
        slug = base_slug
        slug_exists = await db.execute(
            select(Staff).where(Staff.slug == slug, Staff.deleted_at.is_(None))
        )
        if slug_exists.scalar_one_or_none():
            slug = f"{base_slug}-{uuid.uuid4().hex[:4]}"

        # Chừa đúng một chỗ trống tại vị trí được chọn trong bộ môn, các số còn lại liên tục.
        dept_staffs = await self._staffs_in_display_order(db, data.department_id)
        sort_order = max(0, min(data.sort_order, len(dept_staffs)))
        for index, existing in enumerate(dept_staffs):
            existing.sort_order = index if index < sort_order else index + 1

        staff = Staff(
            department_id=data.department_id,
            position_id=data.position_id,
            academic_title_id=data.academic_title_id,
            degree_id=data.degree_id,
            full_name=data.full_name,
            normalized_full_name=normalized_full_name,
            english_name=data.english_name,
            date_of_birth=data.date_of_birth,
            gender=data.gender,
            slug=slug,
            avatar_object_key=data.avatar_object_key,
            email=data.email,
            phone=data.phone,
            website=data.website,
            office=data.office,
            sort_order=sort_order,
            is_active=data.is_active,
            profile_status=data.profile_status,
            is_visible=data.is_visible,
            note=data.note,
            source_type=data.source_type,
            source_note=data.source_note,
            source_file_id=data.source_file_id,
        )
        db.add(staff)
        await db.flush()

        for code, trans_data in data.translations.items():
            if code not in lang_map:
                continue
            
            trans = StaffTranslation(
                staff_id=staff.id,
                language_id=lang_map[code],
                biography=trans_data.biography,
                research_interests=trans_data.research_interests,
            )
            db.add(trans)

        await db.flush()
        db.expire(staff, ["academic_title", "degree"])
        # Load lại đầy đủ
        return await self.get_staff(db, staff.id, lang="vi")

    async def update_staff(self, db: AsyncSession, staff_id: uuid.UUID, data: StaffUpdate) -> Staff:
        staff = await self.get_staff(db, staff_id)
        lang_map = await self.get_language_map(db)
        sent = data.model_fields_set  # có gửi null là xóa giá trị, không gửi là giữ nguyên

        # Kiểm tra validation của department_id mới trước
        new_dept_id = staff.department_id
        if data.department_id is not None:
            dept = await db.get(Department, data.department_id)
            if not dept or dept.deleted_at is not None:
                raise BadRequestException("Bộ môn được chọn không hợp lệ")
            new_dept_id = data.department_id

        if data.position_id is not None:
            pos = await db.get(Position, data.position_id)
            if not pos or pos.deleted_at is not None:
                raise BadRequestException("Chức vụ được chọn không hợp lệ")
            staff.position_id = data.position_id

        if "academic_title_id" in sent:
            if data.academic_title_id:
                title = await db.get(AcademicTitle, data.academic_title_id)
                if not title or title.deleted_at is not None:
                    raise BadRequestException("Học hàm được chọn không hợp lệ")
            staff.academic_title_id = data.academic_title_id

        if "degree_id" in sent:
            if data.degree_id:
                deg = await db.get(Degree, data.degree_id)
                if not deg or deg.deleted_at is not None:
                    raise BadRequestException("Học vị được chọn không hợp lệ")
            staff.degree_id = data.degree_id

        if data.full_name is not None:
            staff.full_name = data.full_name
            staff.normalized_full_name = self.normalize_full_name(data.full_name)
            # Cập nhật slug mới
            base_slug = self.slugify(data.full_name)
            slug = base_slug
            slug_exists = await db.execute(
                select(Staff).where(
                    Staff.slug == slug,
                    Staff.id != staff.id,
                    Staff.deleted_at.is_(None)
                )
            )
            if slug_exists.scalar_one_or_none():
                slug = f"{base_slug}-{uuid.uuid4().hex[:4]}"
            staff.slug = slug

        if "english_name" in sent:
            staff.english_name = data.english_name
        if "date_of_birth" in sent:
            staff.date_of_birth = data.date_of_birth
        if "gender" in sent:
            staff.gender = data.gender
        if "avatar_object_key" in sent:
            staff.avatar_object_key = data.avatar_object_key
        if "email" in sent:
            staff.email = data.email
        if "phone" in sent:
            staff.phone = data.phone
        if "website" in sent:
            staff.website = data.website
        if "office" in sent:
            staff.office = data.office

        # Xử lý sort_order và department_id
        old_dept_id = staff.department_id
        requested_sort = data.sort_order

        if old_dept_id != new_dept_id:
            # Dồn thứ tự ở bộ môn cũ, rồi chèn vào bộ môn mới (mặc định xuống cuối).
            old_dept_staffs = [
                s for s in await self._staffs_in_display_order(db, old_dept_id) if s.id != staff.id
            ]
            self._renumber(old_dept_staffs)

            new_dept_staffs = [
                s for s in await self._staffs_in_display_order(db, new_dept_id) if s.id != staff.id
            ]
            target = len(new_dept_staffs) if requested_sort is None else requested_sort
            staff.department_id = new_dept_id
            new_dept_staffs.insert(max(0, min(target, len(new_dept_staffs))), staff)
            self._renumber(new_dept_staffs)
        elif requested_sort is not None:
            dept_staffs = await self._staffs_in_display_order(db, old_dept_id)
            # Chỉ di chuyển khi người dùng thực sự đổi con số; nếu không thì giữ nguyên
            # vị trí đang hiển thị và chỉ vá lại các số bị trùng/nhảy cóc.
            if requested_sort != staff.sort_order:
                dept_staffs = [s for s in dept_staffs if s.id != staff.id]
                dept_staffs.insert(max(0, min(requested_sort, len(dept_staffs))), staff)
            self._renumber(dept_staffs)

        if data.is_active is not None:
            staff.is_active = data.is_active
        if data.profile_status is not None:
            staff.profile_status = data.profile_status
        if data.is_visible is not None:
            staff.is_visible = data.is_visible
        if "note" in sent:
            staff.note = data.note
        if "source_type" in sent:
            staff.source_type = data.source_type
        if "source_note" in sent:
            staff.source_note = data.source_note
        if "source_file_id" in sent:
            staff.source_file_id = data.source_file_id

        if data.translations is not None:
            for code, trans_data in data.translations.items():
                if code not in lang_map:
                    continue

                matched = None
                for t in staff.translations:
                    if t.language.code == code:
                        matched = t
                        break

                if matched:
                    matched.biography = trans_data.biography
                    matched.research_interests = trans_data.research_interests
                else:
                    new_trans = StaffTranslation(
                        staff_id=staff.id,
                        language_id=lang_map[code],
                        biography=trans_data.biography,
                        research_interests=trans_data.research_interests,
                    )
                    db.add(new_trans)

        await db.flush()
        db.expire(staff, ["academic_title", "degree"])
        return await self.get_staff(db, staff.id, lang="vi")

    async def move_staff(self, db: AsyncSession, staff_id: uuid.UUID, direction: str) -> Staff:
        """Đổi vị trí hiển thị của một cán bộ trong đơn vị: up, down, top hoặc bottom."""
        staff = await self.get_staff(db, staff_id)
        dept_staffs = await self._staffs_in_display_order(db, staff.department_id)

        current = next(index for index, s in enumerate(dept_staffs) if s.id == staff.id)
        last = len(dept_staffs) - 1
        target = {"up": current - 1, "down": current + 1, "top": 0, "bottom": last}[direction]
        target = max(0, min(target, last))

        dept_staffs.insert(target, dept_staffs.pop(current))
        self._renumber(dept_staffs)

        await db.flush()
        return await self.get_staff(db, staff.id, lang="vi")

    async def delete_staff(self, db: AsyncSession, staff_id: uuid.UUID) -> None:
        staff = await self.get_staff(db, staff_id)

        # Dồn thứ tự các giảng viên còn lại trong bộ môn
        remaining = [
            s for s in await self._staffs_in_display_order(db, staff.department_id) if s.id != staff.id
        ]
        self._renumber(remaining)

        staff.deleted_at = datetime.now(UTC)
        await db.flush()

    async def get_stats(
        self,
        db: AsyncSession,
        allowed_department_ids: Optional[set[uuid.UUID]] = None,
    ) -> dict:
        from app.modules.department.models import Department
        from app.modules.position.models import Position
        from app.modules.staff.models import Staff
        from sqlalchemy import func

        dept_cond = [Department.deleted_at.is_(None)]
        staff_cond = [Staff.deleted_at.is_(None)]
        if allowed_department_ids is not None:
            if not allowed_department_ids:
                pos_total = (await db.execute(select(func.count(Position.id)).where(Position.deleted_at.is_(None)))).scalar() or 0
                pos_active = (await db.execute(select(func.count(Position.id)).where(Position.deleted_at.is_(None), Position.is_active == True))).scalar() or 0
                return {
                    "departments": {"total": 0, "active": 0, "inactive": 0},
                    "positions": {"total": pos_total, "active": pos_active, "inactive": pos_total - pos_active},
                    "staffs": {"total": 0, "active": 0, "inactive": 0},
                }
            dept_cond.append(Department.id.in_(allowed_department_ids))
            staff_cond.append(Staff.department_id.in_(allowed_department_ids))

        # 1. Department stats
        dept_total = (await db.execute(select(func.count(Department.id)).where(*dept_cond))).scalar() or 0
        dept_active = (await db.execute(select(func.count(Department.id)).where(*dept_cond, Department.is_active == True))).scalar() or 0
        dept_inactive = dept_total - dept_active

        # 2. Position stats
        pos_total = (await db.execute(select(func.count(Position.id)).where(Position.deleted_at.is_(None)))).scalar() or 0
        pos_active = (await db.execute(select(func.count(Position.id)).where(Position.deleted_at.is_(None), Position.is_active == True))).scalar() or 0
        pos_inactive = pos_total - pos_active

        # 3. Staff stats
        staff_total = (await db.execute(select(func.count(Staff.id)).where(*staff_cond))).scalar() or 0
        staff_active = (await db.execute(select(func.count(Staff.id)).where(*staff_cond, Staff.is_active == True))).scalar() or 0
        staff_inactive = staff_total - staff_active

        return {
            "departments": {"total": dept_total, "active": dept_active, "inactive": dept_inactive},
            "positions": {"total": pos_total, "active": pos_active, "inactive": pos_inactive},
            "staffs": {"total": staff_total, "active": staff_active, "inactive": staff_inactive},
        }


staff_service = StaffService()
