import uuid
import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.modules.article.models import Article
from app.modules.audit.models import AuditLog
from app.modules.auth.models import LoginHistory, RefreshToken, User
from app.modules.category.models import Category
from app.modules.department.models import Department
from app.modules.gallery.models import DepartmentGallery
from app.modules.language.models import Language
from app.modules.position.models import Position, PositionTranslation
from app.modules.program.models import Program
from app.modules.setting.models import Setting
from app.modules.setting.service import SITE_APPEARANCE_KEY
from app.modules.staff.models import Staff


async def _ensure_languages(db_session: AsyncSession) -> dict[str, Language]:
    res = await db_session.execute(select(Language))
    langs = {lang.code: lang for lang in res.scalars().all()}
    changed = False
    if "vi" not in langs:
        vi = Language(
            id=uuid.uuid4(),
            code="vi",
            name="Vietnamese",
            native_name="Tiếng Việt",
            is_default=True,
            is_system=True,
            is_active=True,
            sort_order=0,
        )
        db_session.add(vi)
        langs["vi"] = vi
        changed = True
    if "en" not in langs:
        en = Language(
            id=uuid.uuid4(),
            code="en",
            name="English",
            native_name="English",
            is_default=False,
            is_system=True,
            is_active=True,
            sort_order=1,
        )
        db_session.add(en)
        langs["en"] = en
        changed = True
    if changed:
        await db_session.commit()
    return langs


async def _login_headers(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    res = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers={"x-real-ip": f"login-{uuid.uuid4()}"},
    )
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    client.cookies.clear()
    return {"Authorization": f"Bearer {token}", "x-real-ip": f"req-{uuid.uuid4()}"}


@pytest.mark.asyncio
async def test_admin_cannot_manage_super_admin_account(
    client: AsyncClient, admin_headers: dict[str, str], db_session: AsyncSession
):
    user_id = uuid.uuid4()
    username = f"super_{user_id.hex}"
    db_session.add(User(
        id=user_id,
        username=username,
        email=f"{username}@example.test",
        full_name="Super Admin",
        password_hash=hash_password("Password@123"),
        role="super_admin",
        is_admin=True,
        is_active=True,
    ))
    await db_session.commit()
    try:
        url = f"/api/v1/users/{user_id}"
        for endpoint in ("", "/sessions", "/login-history", "/anomalies"):
            response = await client.get(f"{url}{endpoint}", headers=admin_headers)
            assert response.status_code == 403
        for endpoint in ("/lock", "/unlock", "/restore", "/sessions/revoke-all"):
            response = await client.post(f"{url}{endpoint}", headers=admin_headers)
            assert response.status_code == 403
    finally:
        await db_session.execute(delete(User).where(User.id == user_id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_rbac_faculty_admin_collaborator_and_appearance_flow(
    client: AsyncClient, admin_headers: dict[str, str], db_session: AsyncSession
):
    langs = await _ensure_languages(db_session)
    suffix = uuid.uuid4().hex[:6]
    client.cookies.clear()

    created_user_ids: list[uuid.UUID] = []
    created_dept_ids: list[uuid.UUID] = []
    created_staff_ids: list[uuid.UUID] = []
    created_prog_ids: list[uuid.UUID] = []
    created_article_ids: list[uuid.UUID] = []
    created_gallery_ids: list[uuid.UUID] = []
    created_cat_id: uuid.UUID | None = None
    created_pos_id: uuid.UUID | None = None

    try:
        # 1. Admin tạo Khoa CNTT, Bộ môn con KTPM và Khoa Điện
        cntt_res = await client.post(
            "/api/v1/admin/departments",
            headers=admin_headers,
            json={
                "code": f"CNTT_{suffix}",
                "unit_type": "faculty",
                "thumbnail_object_key": "depts/cntt.jpg",
                "sort_order": 0,
                "is_active": True,
                "translations": {
                    "vi": {"name": f"Khoa Công nghệ thông tin {suffix}", "description": "Mô tả CNTT"},
                    "en": {"name": f"Faculty of IT {suffix}", "description": "IT Description"},
                },
            },
        )
        assert cntt_res.status_code == 201, cntt_res.text
        cntt_id = uuid.UUID(cntt_res.json()["id"])
        created_dept_ids.append(cntt_id)

        ktpm_res = await client.post(
            "/api/v1/admin/departments",
            headers=admin_headers,
            json={
                "code": f"KTPM_{suffix}",
                "unit_type": "department",
                "parent_id": str(cntt_id),
                "thumbnail_object_key": "depts/ktpm.jpg",
                "sort_order": 1,
                "is_active": True,
                "translations": {
                    "vi": {"name": f"Bộ môn Kỹ thuật phần mềm {suffix}", "description": "Bộ môn con"},
                    "en": {"name": f"Dept of Software Engineering {suffix}", "description": "Sub dept"},
                },
            },
        )
        assert ktpm_res.status_code == 201, ktpm_res.text
        ktpm_id = uuid.UUID(ktpm_res.json()["id"])
        created_dept_ids.append(ktpm_id)

        dien_res = await client.post(
            "/api/v1/admin/departments",
            headers=admin_headers,
            json={
                "code": f"DIEN_{suffix}",
                "unit_type": "faculty",
                "thumbnail_object_key": "depts/dien.jpg",
                "sort_order": 2,
                "is_active": True,
                "translations": {
                    "vi": {"name": f"Khoa Điện {suffix}", "description": "Mô tả Khoa Điện"},
                    "en": {"name": f"Faculty of Electrical {suffix}", "description": "EE Description"},
                },
            },
        )
        assert dien_res.status_code == 201, dien_res.text
        dien_id = uuid.UUID(dien_res.json()["id"])
        created_dept_ids.append(dien_id)

        # Tạo 1 chức vụ & 1 danh mục để test giảng viên & bài viết
        pos = Position(id=uuid.uuid4(), sort_order=0, is_active=True)
        db_session.add(pos)
        await db_session.flush()
        db_session.add(
            PositionTranslation(
                id=uuid.uuid4(),
                position_id=pos.id,
                language_id=langs["vi"].id,
                name=f"Giảng viên {suffix}",
            )
        )
        await db_session.commit()
        created_pos_id = pos.id

        cat_res = await client.post(
            "/api/v1/admin/categories",
            headers=admin_headers,
            json={
                "status": "ACTIVE",
                "is_visible": True,
                "translations": {
                    "vi": {"name": f"Tin tức {suffix}", "slug": f"tin-tuc-{suffix}"},
                    "en": {"name": f"News {suffix}", "slug": f"news-{suffix}"},
                },
            },
        )
        assert cat_res.status_code == 201, cat_res.text
        created_cat_id = uuid.UUID(cat_res.json()["id"])

        # 2. Admin tạo faculty_admin thiếu department_id -> phải bị từ chối 422
        bad_fac = await client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={
                "username": f"bad_fac_{suffix}",
                "email": f"bad_fac_{suffix}@test.edu.vn",
                "password": "password123",
                "full_name": "Bad Faculty Admin",
                "role": "faculty_admin",
            },
        )
        assert bad_fac.status_code == 422

        # Tạo faculty_admin hợp lệ cho Khoa CNTT
        fac_username = f"fac_cntt_{suffix}"
        fac_user_res = await client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={
                "username": fac_username,
                "email": f"{fac_username}@test.edu.vn",
                "password": "password123",
                "full_name": "Quản trị Khoa CNTT",
                "role": "faculty_admin",
                "department_id": str(cntt_id),
            },
        )
        assert fac_user_res.status_code == 200, fac_user_res.text
        fac_user_data = fac_user_res.json()
        assert fac_user_data["role"] == "faculty_admin"
        assert fac_user_data["is_admin"] is False
        assert fac_user_data["department_id"] == str(cntt_id)
        assert "Công nghệ thông tin" in (fac_user_data["department_name"] or "")
        created_user_ids.append(uuid.UUID(fac_user_data["id"]))

        # Tạo collaborator
        collab_username = f"collab_{suffix}"
        collab_user_res = await client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={
                "username": collab_username,
                "email": f"{collab_username}@test.edu.vn",
                "password": "password123",
                "full_name": "Cộng tác viên Tin tức",
                "role": "collaborator",
            },
        )
        assert collab_user_res.status_code == 200, collab_user_res.text
        collab_user_data = collab_user_res.json()
        assert collab_user_data["role"] == "collaborator"
        assert collab_user_data["is_admin"] is False
        created_user_ids.append(uuid.UUID(collab_user_data["id"]))

        fac_headers = await _login_headers(client, fac_username, "password123")
        collab_headers = await _login_headers(client, collab_username, "password123")

        # Kiểm tra /auth/me của faculty_admin trả đủ allowed_department_ids (Khoa CNTT + Bộ môn KTPM)
        me_fac = await client.get("/api/v1/auth/me", headers=fac_headers)
        assert me_fac.status_code == 200
        me_fac_json = me_fac.json()
        assert me_fac_json["role"] == "faculty_admin"
        assert set(me_fac_json["allowed_department_ids"]) == {str(cntt_id), str(ktpm_id)}

        # 3. Kiểm tra quyền của faculty_admin
        # 3a. Sửa được Khoa CNTT & Bộ môn con KTPM, nhưng bị chặn 403 khi sửa Khoa Điện hoặc tạo/xóa Khoa
        upd_cntt = await client.put(
            f"/api/v1/admin/departments/{cntt_id}",
            headers=fac_headers,
            json={
                "office": "Nhà A1 - Tầng 4",
                "translations": {
                    "vi": {"name": f"Khoa Công nghệ thông tin {suffix}", "mission": "<p>Sứ mệnh mới</p>"},
                    "en": {"name": f"Faculty of IT {suffix}", "mission": "<p>New mission</p>"},
                },
            },
        )
        assert upd_cntt.status_code == 200, upd_cntt.text
        assert upd_cntt.json()["office"] == "Nhà A1 - Tầng 4"

        upd_dien_forbidden = await client.put(
            f"/api/v1/admin/departments/{dien_id}",
            headers=fac_headers,
            json={"office": "Hack Khoa Điện"},
        )
        assert upd_dien_forbidden.status_code == 403

        create_dept_forbidden = await client.post(
            "/api/v1/admin/departments",
            headers=fac_headers,
            json={
                "code": f"HACK_{suffix}",
                "unit_type": "faculty",
                "thumbnail_object_key": "x.jpg",
                "translations": {"vi": {"name": "X"}, "en": {"name": "X"}},
            },
        )
        assert create_dept_forbidden.status_code == 403
        assert (await client.delete(f"/api/v1/admin/departments/{cntt_id}", headers=fac_headers)).status_code == 403

        # 3b. Giảng viên: thêm được vào Khoa CNTT & Bộ môn KTPM, bị chặn 403 khi thêm vào Khoa Điện
        staff_cntt = await client.post(
            "/api/v1/admin/staffs",
            headers=fac_headers,
            json={
                "department_id": str(cntt_id),
                "position_id": str(created_pos_id),
                "full_name": f"TS. Nguyễn Văn CNTT {suffix}",
                "avatar_object_key": "staffs/a.jpg",
                "sort_order": 0,
                "is_active": True,
                "translations": {"vi": {"biography": "Tiểu sử"}},
            },
        )
        assert staff_cntt.status_code == 201, staff_cntt.text
        created_staff_ids.append(uuid.UUID(staff_cntt.json()["id"]))

        staff_dien_forbidden = await client.post(
            "/api/v1/admin/staffs",
            headers=fac_headers,
            json={
                "department_id": str(dien_id),
                "position_id": str(created_pos_id),
                "full_name": f"TS. Trần Văn Điện {suffix}",
                "avatar_object_key": "staffs/b.jpg",
                "sort_order": 0,
                "is_active": True,
                "translations": {},
            },
        )
        assert staff_dien_forbidden.status_code == 403

        # 3c. Chương trình đào tạo: tạo/sửa được CTĐT Khoa CNTT + academic-profile, bị chặn 403 với Khoa Điện
        prog_dien_admin = await client.post(
            "/api/v1/admin/programs",
            headers=admin_headers,
            json={
                "department_id": str(dien_id),
                "code": f"7520201_{suffix}",
                "degree_level": "bachelor",
                "translations": {"vi": {"name": f"Kỹ thuật điện {suffix}"}},
            },
        )
        assert prog_dien_admin.status_code == 201, prog_dien_admin.text
        prog_dien_id = uuid.UUID(prog_dien_admin.json()["id"])
        created_prog_ids.append(prog_dien_id)

        prog_cntt = await client.post(
            "/api/v1/admin/programs",
            headers=fac_headers,
            json={
                "department_id": str(cntt_id),
                "code": f"7480201_{suffix}",
                "degree_level": "bachelor",
                "translations": {"vi": {"name": f"Công nghệ thông tin {suffix}"}},
            },
        )
        assert prog_cntt.status_code == 201, prog_cntt.text
        prog_cntt_id = uuid.UUID(prog_cntt.json()["id"])
        created_prog_ids.append(prog_cntt_id)

        acad_cntt = await client.put(
            f"/api/v1/admin/programs/{prog_cntt_id}/academic-profile",
            headers=fac_headers,
            json={
                "versions": [
                    {
                        "version_year": 2026,
                        "cohort_code": "K67",
                        "total_credits": 150,
                        "is_current": True,
                        "is_published": True,
                        "sort_order": 0,
                        "translations": {"vi": {"title": "Khung CTĐT 2026"}},
                        "documents": [],
                        "outcomes": [
                            {
                                "code": "PLO1",
                                "outcome_type": "learning_outcome",
                                "sort_order": 0,
                                "translations": {"vi": {"content": "Áp dụng kiến thức nền tảng CNTT"}},
                            }
                        ],
                        "courses": [
                            {
                                "course_code": f"IT101_{suffix}",
                                "row_type": "course",
                                "credits": 3,
                                "sort_order": 0,
                                "translations": {"vi": {"name": "Nhập môn lập trình"}},
                            }
                        ],
                    }
                ]
            },
        )
        assert acad_cntt.status_code == 200, acad_cntt.text

        assert (
            await client.put(
                f"/api/v1/admin/programs/{prog_dien_id}",
                headers=fac_headers,
                json={"code": f"HACK_{suffix}"},
            )
        ).status_code == 403

        # 3d. faculty_admin bị chặn 403 khi truy cập /settings, /users, /menus, /banners, /audit-logs
        for forbidden_url in (
            "/api/v1/admin/settings",
            "/api/v1/users",
            "/api/v1/admin/menus",
            "/api/v1/admin/banners",
            "/api/v1/admin/audit-logs",
        ):
            res = await client.get(forbidden_url, headers=fac_headers)
            assert res.status_code == 403, f"Expected 403 on {forbidden_url}, got {res.status_code}"

        # 3e. faculty_admin tạo bài viết không truyền department_id -> tự động gán Khoa CNTT
        fac_art_res = await client.post(
            "/api/v1/admin/articles",
            headers=fac_headers,
            json={
                "category_id": str(created_cat_id),
                "status": "PUBLISHED",
                "is_draft": False,
                "is_pinned": True,
                "translations": {
                    "vi": {
                        "title": f"Bài viết Khoa CNTT {suffix}",
                        "content": "<p>Nội dung chính thống của Khoa CNTT.</p>",
                    }
                },
            },
        )
        assert fac_art_res.status_code == 201, fac_art_res.text
        fac_article_id = uuid.UUID(fac_art_res.json()["id"])
        created_article_ids.append(fac_article_id)
        assert fac_art_res.json()["department_id"] == str(cntt_id)

        faculty_url = f"/api/v1/users/{fac_user_data['id']}"
        configured = await client.put(
            faculty_url,
            headers=admin_headers,
            json={"can_manage_programs": False, "article_category_ids": []},
        )
        assert configured.status_code == 200, configured.text
        assert configured.json()["can_manage_programs"] is False
        assert configured.json()["article_category_ids"] == []

        self_update = await client.put(
            faculty_url,
            headers=fac_headers,
            json={"can_manage_programs": True, "article_category_ids": None},
        )
        assert self_update.status_code == 200, self_update.text
        assert self_update.json()["can_manage_programs"] is False
        assert self_update.json()["article_category_ids"] == []

        assert (
            await client.put(
                f"/api/v1/admin/programs/{prog_cntt_id}",
                headers=fac_headers,
                json={"code": "no-program-access"},
            )
        ).status_code == 403
        article_url = f"/api/v1/admin/articles/{fac_article_id}"
        assert (await client.get(article_url, headers=fac_headers)).status_code == 200
        assert (
            await client.patch(f"{article_url}/attributes", headers=fac_headers, json={"is_pinned": False})
        ).status_code == 403

        granted = await client.put(
            faculty_url,
            headers=admin_headers,
            json={"can_manage_programs": True, "article_category_ids": [str(created_cat_id)]},
        )
        assert granted.status_code == 200, granted.text
        refreshed = (await client.get("/api/v1/auth/me", headers=fac_headers)).json()
        assert refreshed["can_manage_programs"] is True
        assert refreshed["article_category_ids"] == [str(created_cat_id)]
        assert (
            await client.patch(f"{article_url}/attributes", headers=fac_headers, json={"is_pinned": False})
        ).status_code == 200
        assert (
            await client.put(article_url, headers=fac_headers, json={"category_id": str(uuid.uuid4())})
        ).status_code == 403

        # faculty_admin truyền department_id của Khoa Điện -> 403
        fac_art_dien = await client.post(
            "/api/v1/admin/articles",
            headers=fac_headers,
            json={
                "category_id": str(created_cat_id),
                "department_id": str(dien_id),
                "status": "DRAFT",
                "is_draft": True,
                "translations": {"vi": {"title": "Bài sai khoa", "content": "<p>x</p>"}},
            },
        )
        assert fac_art_dien.status_code == 403

        gallery_list_url = "/api/v1/admin/galleries"
        for department_id, title in ((cntt_id, "Album CNTT"), (dien_id, "Album Điện")):
            gallery = await client.post(
                gallery_list_url,
                headers=admin_headers,
                json={"department_id": str(department_id), "translations": {"vi": {"title": title}}},
            )
            assert gallery.status_code == 201, gallery.text
            assert gallery.json()["is_pinned"] is False
            created_gallery_ids.append(uuid.UUID(gallery.json()["id"]))

        pinned = await client.put(
            f"{gallery_list_url}/{created_gallery_ids[0]}",
            headers=fac_headers,
            json={"is_pinned": True},
        )
        assert pinned.status_code == 200 and pinned.json()["is_pinned"] is True
        denied = await client.put(
            f"{gallery_list_url}/{created_gallery_ids[1]}",
            headers=fac_headers,
            json={"is_pinned": True},
        )
        assert denied.status_code == 403
        public_galleries = await client.get("/api/v1/portal/galleries")
        assert public_galleries.json()[0]["id"] == str(created_gallery_ids[0])

        # 4. Kiểm tra quyền của collaborator
        # 4a. Tạo & sửa bài của chính mình -> thành công
        collab_art_res = await client.post(
            "/api/v1/admin/articles",
            headers=collab_headers,
            json={
                "category_id": str(created_cat_id),
                "status": "PUBLISHED",
                "is_draft": False,
                "is_pinned": False,
                "translations": {
                    "vi": {
                        "title": f"Bài cộng tác viên {suffix}",
                        "content": "<p>Tin hoạt động sinh viên.</p>",
                    }
                },
            },
        )
        assert collab_art_res.status_code == 201, collab_art_res.text
        collab_article_id = uuid.UUID(collab_art_res.json()["id"])
        created_article_ids.append(collab_article_id)

        collab_upd_own = await client.put(
            f"/api/v1/admin/articles/{collab_article_id}",
            headers=collab_headers,
            json={
                "translations": {
                    "vi": {
                        "title": f"Bài cộng tác viên đã sửa {suffix}",
                        "content": "<p>Nội dung cập nhật.</p>",
                    }
                }
            },
        )
        assert collab_upd_own.status_code == 200

        article_url = f"/api/v1/admin/articles/{collab_article_id}"
        denied_program = await client.put(
            article_url, headers=collab_headers, json={"program_id": str(prog_dien_id)}
        )
        assert denied_program.status_code == 400

        publish_program = await client.put(
            f"/api/v1/admin/programs/{prog_cntt_id}",
            headers=admin_headers,
            json={"is_published": True},
        )
        assert publish_program.status_code == 200
        selected_program = await client.put(
            article_url, headers=collab_headers, json={"program_id": str(prog_cntt_id)}
        )
        assert selected_program.status_code == 200
        assert selected_program.json()["program_id"] == str(prog_cntt_id)

        updated_by_admin = await client.put(
            article_url,
            headers=admin_headers,
            json={"department_id": str(cntt_id), "is_pinned": True},
        )
        assert updated_by_admin.status_code == 200
        for payload in ({"department_id": None}, {"is_pinned": False}):
            response = await client.put(article_url, headers=collab_headers, json=payload)
            assert response.status_code == 403
        response = await client.patch(
            f"{article_url}/attributes", headers=collab_headers, json={"is_pinned": False}
        )
        assert response.status_code == 403

        # 4b. Collaborator không được bật is_pinned -> 403
        collab_pin_forbidden = await client.patch(
            f"/api/v1/admin/articles/{collab_article_id}/attributes",
            headers=collab_headers,
            json={"is_pinned": True},
        )
        assert collab_pin_forbidden.status_code == 403

        # 4c. Collaborator chỉ nhìn thấy bài của mình trong danh sách & bị chặn 403 khi sửa/xóa bài người khác
        collab_list = await client.get("/api/v1/admin/articles", headers=collab_headers)
        assert collab_list.status_code == 200
        listed_ids = {item["id"] for item in collab_list.json()["items"]}
        assert str(collab_article_id) in listed_ids
        assert str(fac_article_id) not in listed_ids

        assert (
            await client.put(
                f"/api/v1/admin/articles/{fac_article_id}",
                headers=collab_headers,
                json={"translations": {"vi": {"title": "Hack", "content": "<p>x</p>"}}},
            )
        ).status_code == 403
        assert (
            await client.delete(f"/api/v1/admin/articles/{fac_article_id}", headers=collab_headers)
        ).status_code == 403

        # 4d. Collaborator bị chặn 403 khi gọi các API quản trị giảng viên / khoa / CTĐT / giao diện / user
        assert (await client.get("/api/v1/admin/staffs", headers=collab_headers)).status_code == 403
        assert (await client.get(f"/api/v1/admin/departments/{cntt_id}", headers=collab_headers)).status_code == 403
        assert (
            await client.put(f"/api/v1/admin/departments/{cntt_id}", headers=collab_headers, json={"office": "x"})
        ).status_code == 403
        assert (await client.get(f"/api/v1/admin/programs/{prog_cntt_id}", headers=collab_headers)).status_code == 403
        assert (await client.get("/api/v1/admin/galleries", headers=collab_headers)).status_code == 403
        assert (await client.get("/api/v1/admin/settings", headers=collab_headers)).status_code == 403
        assert (await client.get("/api/v1/users", headers=collab_headers)).status_code == 403

        # 5. Kiểm tra lưu & đọc theme_preset, custom_theme_color, special_effect qua /settings
        current_settings = (await client.get("/api/v1/admin/settings", headers=admin_headers)).json()

        # Mã HEX không hợp lệ (chống CSS injection) -> 422
        bad_hex_res = await client.put(
            "/api/v1/admin/settings",
            headers=admin_headers,
            json={
                **current_settings,
                "theme_preset": "custom",
                "custom_theme_color": "#860012; background:url(x)",
            },
        )
        assert bad_hex_res.status_code == 422

        # Khoảng ngày không hợp lệ (end_date < start_date) -> 422
        bad_date_res = await client.put(
            "/api/v1/admin/settings",
            headers=admin_headers,
            json={
                **current_settings,
                "special_effect": {
                    "mode": "scheduled",
                    "effect_type": "tet",
                    "start_date": "2027-02-10",
                    "end_date": "2027-02-01",
                },
            },
        )
        assert bad_date_res.status_code == 422

        # Lưu cấu hình hợp lệ
        valid_appearance = {
            **current_settings,
            "theme_preset": "custom",
            "custom_theme_color": "#1D5A46",
            "special_effect": {
                "mode": "scheduled",
                "auto_holiday": True,
                "effect_type": "teachers_day",
                "intensity": "subtle",
                "home_only": False,
                "show_greeting_banner": True,
                "greeting_title_vi": "Chào mừng Ngày Nhà giáo Việt Nam 20/11",
                "greeting_title_en": "Happy Vietnamese Teachers' Day 20/11",
                "greeting_message_vi": "Kính chúc quý Thầy Cô sức khỏe, hạnh phúc và thành công.",
                "greeting_message_en": "Wishing all teachers health, happiness, and success.",
                "start_date": "2026-11-18",
                "end_date": "2026-11-22",
            },
        }
        save_settings_res = await client.put(
            "/api/v1/admin/settings",
            headers=admin_headers,
            json=valid_appearance,
        )
        assert save_settings_res.status_code == 200, save_settings_res.text

        portal_settings = (await client.get("/api/v1/portal/settings")).json()
        assert portal_settings["theme_preset"] == "custom"
        assert portal_settings["custom_theme_color"] == "#1d5a46"
        assert portal_settings["special_effect"]["mode"] == "scheduled"
        assert portal_settings["special_effect"]["effect_type"] == "teachers_day"
        assert portal_settings["special_effect"]["greeting_title_vi"] == "Chào mừng Ngày Nhà giáo Việt Nam 20/11"
        assert portal_settings["special_effect"]["start_date"] == "2026-11-18"
        assert portal_settings["special_effect"]["end_date"] == "2026-11-22"

    finally:
        await db_session.execute(delete(Setting).where(Setting.key == SITE_APPEARANCE_KEY))
        if created_article_ids:
            await db_session.execute(delete(Article).where(Article.id.in_(created_article_ids)))
        if created_gallery_ids:
            await db_session.execute(
                delete(DepartmentGallery).where(DepartmentGallery.id.in_(created_gallery_ids))
            )
        if created_prog_ids:
            for pid in created_prog_ids:
                prog_obj = await db_session.get(Program, pid)
                if prog_obj:
                    await db_session.delete(prog_obj)
        if created_staff_ids:
            await db_session.execute(delete(Staff).where(Staff.id.in_(created_staff_ids)))
        if created_cat_id:
            cat_obj = await db_session.get(Category, created_cat_id)
            if cat_obj:
                await db_session.delete(cat_obj)
        if created_pos_id:
            pos_obj = await db_session.get(Position, created_pos_id)
            if pos_obj:
                await db_session.delete(pos_obj)
        if created_user_ids:
            await db_session.execute(delete(LoginHistory).where(LoginHistory.user_id.in_(created_user_ids)))
            await db_session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(created_user_ids)))
            await db_session.execute(delete(AuditLog).where(AuditLog.actor_id.in_(created_user_ids)))
            await db_session.execute(delete(User).where(User.id.in_(created_user_ids)))
        for did in reversed(created_dept_ids):
            dept_obj = await db_session.get(Department, did)
            if dept_obj:
                await db_session.delete(dept_obj)
        await db_session.commit()


@pytest.mark.asyncio
async def test_review_fixes_media_scope_faculty_exception_and_inactive_department(
    client: AsyncClient, admin_headers: dict[str, str], db_session: AsyncSession
):
    """
    Kiểm thử hồi quy cho 3 nhóm điểm lệch từ code review:
    1. Media Admin Router: chặn cộng tác viên tạo thư mục / duyệt cây thư mục / sao chép / upload sai phạm vi / đọc media ngoài bài viết của mình.
    2. Phạm vi Tài khoản Khoa: không cho phép faculty_admin thao tác bài viết ngoài allowed_department_ids kể cả khi chính họ là author_id.
    3. Đơn vị ngừng hoạt động (is_active=False): từ chối khi gán tài khoản hoặc bài viết, và vô hiệu hóa phạm vi Khoa khi đơn vị gốc ngừng hoạt động.
    """
    import io
    from unittest.mock import MagicMock
    from PIL import Image
    from app.modules.media.models import MediaItem
    from app.modules.media.routers.admin import media_service

    await _ensure_languages(db_session)
    suffix = uuid.uuid4().hex[:6]
    client.cookies.clear()

    png_buf = io.BytesIO()
    Image.new("RGB", (8, 8), color=(134, 0, 18)).save(png_buf, format="PNG")
    valid_png = png_buf.getvalue()

    stored_objects: dict[str, bytes] = {}
    fake_s3 = MagicMock()

    def _put_object(Bucket, Key, Body, **kwargs):
        stored_objects[Key] = Body if isinstance(Body, bytes) else Body.read()
        return {}

    def _get_object(Bucket, Key, **kwargs):
        return {"Body": io.BytesIO(stored_objects.get(Key, valid_png))}

    fake_s3.put_object.side_effect = _put_object
    fake_s3.get_object.side_effect = _get_object
    fake_s3.copy_object.return_value = {}
    fake_s3.delete_object.return_value = {}
    fake_s3.generate_presigned_url.return_value = "http://localhost:9000/signed-download"
    fake_s3.generate_presigned_post.return_value = {
        "url": "http://localhost:9000/bucket",
        "fields": {"key": "files/test"},
    }

    prev_s3 = getattr(media_service, "_s3_client", None)
    prev_checked = getattr(media_service, "_bucket_checked", False)
    media_service.s3_client = fake_s3

    created_user_ids: list[uuid.UUID] = []
    created_dept_ids: list[uuid.UUID] = []
    created_article_ids: list[uuid.UUID] = []
    created_media_ids: list[uuid.UUID] = []
    created_cat_id: uuid.UUID | None = None

    try:
        # Tạo danh mục + Khoa CNTT (active), Khoa Điện (active), Khoa Ngừng Hoạt Động (is_active=False)
        cat_res = await client.post(
            "/api/v1/admin/categories",
            headers=admin_headers,
            json={
                "status": "ACTIVE",
                "is_visible": True,
                "translations": {
                    "vi": {"name": f"Tin kiểm thử {suffix}", "slug": f"tin-kiem-thu-{suffix}"},
                    "en": {"name": f"Test News {suffix}", "slug": f"test-news-{suffix}"},
                },
            },
        )
        assert cat_res.status_code == 201, cat_res.text
        created_cat_id = uuid.UUID(cat_res.json()["id"])

        cntt_res = await client.post(
            "/api/v1/admin/departments",
            headers=admin_headers,
            json={
                "code": f"REV_CNTT_{suffix}",
                "unit_type": "faculty",
                "thumbnail_object_key": "depts/rev-cntt.jpg",
                "is_active": True,
                "translations": {
                    "vi": {"name": f"Khoa CNTT Review {suffix}"},
                    "en": {"name": f"IT Faculty Review {suffix}"},
                },
            },
        )
        assert cntt_res.status_code == 201, cntt_res.text
        cntt_id = uuid.UUID(cntt_res.json()["id"])
        created_dept_ids.append(cntt_id)

        dien_res = await client.post(
            "/api/v1/admin/departments",
            headers=admin_headers,
            json={
                "code": f"REV_DIEN_{suffix}",
                "unit_type": "faculty",
                "thumbnail_object_key": "depts/rev-dien.jpg",
                "is_active": True,
                "translations": {
                    "vi": {"name": f"Khoa Điện Review {suffix}"},
                    "en": {"name": f"EE Faculty Review {suffix}"},
                },
            },
        )
        assert dien_res.status_code == 201, dien_res.text
        dien_id = uuid.UUID(dien_res.json()["id"])
        created_dept_ids.append(dien_id)

        inactive_res = await client.post(
            "/api/v1/admin/departments",
            headers=admin_headers,
            json={
                "code": f"REV_INACT_{suffix}",
                "unit_type": "faculty",
                "thumbnail_object_key": "depts/rev-inact.jpg",
                "is_active": False,
                "translations": {
                    "vi": {"name": f"Khoa Ngừng Hoạt Động {suffix}"},
                    "en": {"name": f"Inactive Faculty {suffix}"},
                },
            },
        )
        assert inactive_res.status_code == 201, inactive_res.text
        inactive_dept_id = uuid.UUID(inactive_res.json()["id"])
        created_dept_ids.append(inactive_dept_id)

        # --- KIỂM THỬ 3: Không cho phép gán đơn vị có is_active=False cho User hoặc Article ---
        bad_fac_user = await client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={
                "username": f"fac_inact_{suffix}",
                "email": f"fac_inact_{suffix}@vinhuni.edu.vn",
                "password": "Password@123",
                "full_name": "Tài khoản Khoa ngừng HĐ",
                "role": "faculty_admin",
                "department_id": str(inactive_dept_id),
            },
        )
        assert bad_fac_user.status_code == 400, bad_fac_user.text

        bad_collab_user = await client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={
                "username": f"col_inact_{suffix}",
                "email": f"col_inact_{suffix}@vinhuni.edu.vn",
                "password": "Password@123",
                "full_name": "CTV đơn vị ngừng HĐ",
                "role": "collaborator",
                "department_id": str(inactive_dept_id),
            },
        )
        assert bad_collab_user.status_code == 400, bad_collab_user.text

        # Tạo tài khoản CTV hợp lệ (sẽ nâng lên faculty_admin ở bước sau để test ngoại lệ author_id)
        collab_res = await client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={
                "username": f"rev_collab_{suffix}",
                "email": f"rev_collab_{suffix}@vinhuni.edu.vn",
                "password": "Password@123",
                "full_name": "Cộng tác viên Review",
                "role": "collaborator",
            },
        )
        assert collab_res.status_code == 200, collab_res.text
        collab_id = uuid.UUID(collab_res.json()["id"])
        created_user_ids.append(collab_id)

        # Cập nhật user sang đơn vị is_active=False cũng phải bị từ chối 400
        upd_to_inactive = await client.put(
            f"/api/v1/users/{collab_id}",
            headers=admin_headers,
            json={"role": "faculty_admin", "department_id": str(inactive_dept_id)},
        )
        assert upd_to_inactive.status_code == 400, upd_to_inactive.text

        # Tạo bài viết với department_id ngừng hoạt động -> 400
        bad_art_inactive = await client.post(
            "/api/v1/admin/articles",
            headers=admin_headers,
            json={
                "category_id": str(created_cat_id),
                "department_id": str(inactive_dept_id),
                "status": "DRAFT",
                "is_draft": True,
                "translations": {"vi": {"title": f"Bài khoa ngừng HĐ {suffix}", "content": "<p>x</p>"}},
            },
        )
        assert bad_art_inactive.status_code == 400, bad_art_inactive.text

        collab_headers = await _login_headers(client, f"rev_collab_{suffix}", "Password@123")

        # --- KIỂM THỬ 1: Media Admin Router giới hạn chặt quyền Cộng tác viên ---
        folder_res = await client.post(
            "/api/v1/admin/media/folders",
            headers=admin_headers,
            json={"name": f"AdminFolder_{suffix}", "parent_id": None},
        )
        assert folder_res.status_code == 200, folder_res.text
        admin_folder_id = uuid.UUID(folder_res.json()["id"])
        created_media_ids.append(admin_folder_id)

        admin_upload_res = await client.post(
            "/api/v1/admin/media/upload",
            headers=admin_headers,
            files={"file": ("admin.png", valid_png, "image/png")},
        )
        assert admin_upload_res.status_code == 200, admin_upload_res.text
        admin_media_id = uuid.UUID(admin_upload_res.json()["id"])
        created_media_ids.append(admin_media_id)

        # Cộng tác viên bị chặn 403 trên toàn bộ thao tác quản lý thư viện chung
        assert (
            await client.post(
                "/api/v1/admin/media/folders",
                headers=collab_headers,
                json={"name": "CollabFolder", "parent_id": None},
            )
        ).status_code == 403
        assert (await client.get("/api/v1/admin/media", headers=collab_headers)).status_code == 403
        assert (
            await client.post(
                f"/api/v1/admin/media/{admin_media_id}/copy",
                headers=collab_headers,
                json={"dest_parent_id": None},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/admin/media/{admin_media_id}/rename",
                headers=collab_headers,
                json={"name": "hacked.png"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/admin/media/{admin_media_id}/move",
                headers=collab_headers,
                json={"parent_id": str(admin_folder_id)},
            )
        ).status_code == 403
        assert (
            await client.delete(f"/api/v1/admin/media/{admin_media_id}", headers=collab_headers)
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/admin/media/presigned-upload",
                headers=collab_headers,
                params={"filename": "a.png", "content_type": "image/png"},
            )
        ).status_code == 403

        # Cộng tác viên bị chặn upload vào thư mục hoặc upload SVG/nhị phân tùy ý
        assert (
            await client.post(
                "/api/v1/admin/media/upload",
                headers=collab_headers,
                data={"parent_id": str(admin_folder_id)},
                files={"file": ("collab.png", valid_png, "image/png")},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/admin/media/upload",
                headers=collab_headers,
                files={"file": ("vector.svg", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>', "image/svg+xml")},
            )
        ).status_code == 403

        # Cộng tác viên bị chặn đọc URL / tải media không thuộc bài viết của mình
        assert (
            await client.get(f"/api/v1/admin/media/{admin_media_id}/url", headers=collab_headers)
        ).status_code == 403
        assert (
            await client.get(f"/api/v1/admin/media/{admin_media_id}/download", headers=collab_headers)
        ).status_code == 403
        assert (
            await client.get(
                f"/api/v1/admin/media/{admin_media_id}/presigned-download",
                headers=collab_headers,
            )
        ).status_code == 403

        avatar_endpoint = "/api/v1/admin/profile"
        denied_avatar = await client.put(
            avatar_endpoint, headers=collab_headers, json={"avatar_id": str(admin_media_id)}
        )
        assert denied_avatar.status_code == 403

        # Cộng tác viên được phép upload ảnh phục vụ bài viết và truy cập khi đã gắn vào bài viết của mình
        collab_upload_res = await client.post(
            "/api/v1/admin/media/upload",
            headers=collab_headers,
            files={"file": ("article-thumb.png", valid_png, "image/png")},
        )
        assert collab_upload_res.status_code == 200, collab_upload_res.text
        collab_media_id = uuid.UUID(collab_upload_res.json()["id"])
        collab_obj_key = collab_upload_res.json()["object_key"]
        created_media_ids.append(collab_media_id)

        # Tạo bài viết cá nhân của CTV (department_id = None) gắn collab_obj_key
        personal_art_res = await client.post(
            "/api/v1/admin/articles",
            headers=collab_headers,
            json={
                "category_id": str(created_cat_id),
                "thumbnail_object_key": collab_obj_key,
                "status": "PUBLISHED",
                "is_draft": False,
                "translations": {
                    "vi": {
                        "title": f"Bài cá nhân trước khi chuyển Khoa {suffix}",
                        "content": "<p>Nội dung bài viết cá nhân.</p>",
                    }
                },
            },
        )
        assert personal_art_res.status_code == 201, personal_art_res.text
        personal_article_id = uuid.UUID(personal_art_res.json()["id"])
        created_article_ids.append(personal_article_id)

        assert (
            await client.get(f"/api/v1/admin/media/{collab_media_id}/url", headers=collab_headers)
        ).status_code == 200
        assert (
            await client.get(f"/api/v1/admin/media/{collab_media_id}/download", headers=collab_headers)
        ).status_code == 200

        # Tạo thêm 1 bài do chính user này viết nhưng được Admin chuyển sang Khoa Điện (dien_id)
        dien_authored_res = await client.post(
            "/api/v1/admin/articles",
            headers=collab_headers,
            json={
                "category_id": str(created_cat_id),
                "status": "PUBLISHED",
                "is_draft": False,
                "translations": {
                    "vi": {
                        "title": f"Bài viết thuộc Khoa Điện {suffix}",
                        "content": "<p>Nội dung thuộc Khoa Điện.</p>",
                    }
                },
            },
        )
        assert dien_authored_res.status_code == 201, dien_authored_res.text
        dien_authored_id = uuid.UUID(dien_authored_res.json()["id"])
        created_article_ids.append(dien_authored_id)

        move_to_dien = await client.put(
            f"/api/v1/admin/articles/{dien_authored_id}",
            headers=admin_headers,
            json={"department_id": str(dien_id)},
        )
        assert move_to_dien.status_code == 200, move_to_dien.text

        # --- KIỂM THỬ 2: Nâng tài khoản lên faculty_admin của Khoa CNTT -> chặn mọi bài ngoài CNTT dù author_id là chính mình ---
        promote_res = await client.put(
            f"/api/v1/users/{collab_id}",
            headers=admin_headers,
            json={"role": "faculty_admin", "department_id": str(cntt_id)},
        )
        assert promote_res.status_code == 200, promote_res.text

        fac_headers = await _login_headers(client, f"rev_collab_{suffix}", "Password@123")

        fac_list_res = await client.get("/api/v1/admin/articles", headers=fac_headers)
        assert fac_list_res.status_code == 200
        fac_listed_ids = {item["id"] for item in fac_list_res.json()["items"]}
        assert str(personal_article_id) not in fac_listed_ids
        assert str(dien_authored_id) not in fac_listed_ids

        for out_of_scope_id in (personal_article_id, dien_authored_id):
            assert (
                await client.get(f"/api/v1/admin/articles/{out_of_scope_id}", headers=fac_headers)
            ).status_code == 403
            assert (
                await client.put(
                    f"/api/v1/admin/articles/{out_of_scope_id}",
                    headers=fac_headers,
                    json={"translations": {"vi": {"title": "Sửa trái phạm vi", "content": "<p>x</p>"}}},
                )
            ).status_code == 403
            assert (
                await client.delete(f"/api/v1/admin/articles/{out_of_scope_id}", headers=fac_headers)
            ).status_code == 403

        # Media của bài viết ngoài phạm vi Khoa CNTT cũng bị chặn 403 đối với faculty_admin
        assert (
            await client.get(f"/api/v1/admin/media/{collab_media_id}/url", headers=fac_headers)
        ).status_code == 403

        # Ngừng hoạt động Khoa CNTT (is_active=False) -> vô hiệu hóa phạm vi của faculty_admin
        deact_cntt = await client.put(
            f"/api/v1/admin/departments/{cntt_id}",
            headers=admin_headers,
            json={"is_active": False},
        )
        assert deact_cntt.status_code == 200, deact_cntt.text

        me_deact = (await client.get("/api/v1/auth/me", headers=fac_headers)).json()
        assert me_deact["allowed_department_ids"] == []
        inactive_upload = await client.post(
            "/api/v1/admin/media/upload",
            headers=fac_headers,
            files={"file": ("inactive.png", valid_png, "image/png")},
        )
        assert inactive_upload.status_code == 403
        assert (
            await client.get(f"/api/v1/admin/departments/{cntt_id}", headers=fac_headers)
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/admin/articles",
                headers=fac_headers,
                json={
                    "category_id": str(created_cat_id),
                    "status": "DRAFT",
                    "is_draft": True,
                    "translations": {"vi": {"title": "Bài khi khoa tạm ngưng", "content": "<p>x</p>"}},
                },
            )
        ).status_code == 403

    finally:
        media_service._s3_client = prev_s3
        media_service._bucket_checked = prev_checked
        if created_article_ids:
            await db_session.execute(delete(Article).where(Article.id.in_(created_article_ids)))
        if created_media_ids:
            await db_session.execute(delete(MediaItem).where(MediaItem.id.in_(created_media_ids)))
        if created_cat_id:
            cat_obj = await db_session.get(Category, created_cat_id)
            if cat_obj:
                await db_session.delete(cat_obj)
        if created_user_ids:
            await db_session.execute(delete(LoginHistory).where(LoginHistory.user_id.in_(created_user_ids)))
            await db_session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(created_user_ids)))
            await db_session.execute(delete(AuditLog).where(AuditLog.actor_id.in_(created_user_ids)))
            await db_session.execute(delete(User).where(User.id.in_(created_user_ids)))
        for did in reversed(created_dept_ids):
            dept_obj = await db_session.get(Department, did)
            if dept_obj:
                await db_session.delete(dept_obj)
        await db_session.commit()
