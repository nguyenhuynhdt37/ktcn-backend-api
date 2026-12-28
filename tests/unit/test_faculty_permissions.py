from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.core.database import get_db
from app.core.exceptions import setup_exception_handlers
from app.modules.article.routers.admin import router as article_router
from app.modules.article.service import article_service
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schemas import UserResponse, UserUpdate
from app.modules.department.routers.admin import admin_router as department_router
from app.modules.gallery.routers import admin_router as gallery_router
from app.modules.staff.routers.admin import admin_router as staff_router


def test_faculty_permissions_accept_only_known_modules():
    assert UserUpdate.model_validate({"faculty_permissions": []}).faculty_permissions == []
    with pytest.raises(ValidationError):
        UserUpdate.model_validate({"faculty_permissions": ["user"]})


@pytest.mark.asyncio
async def test_faculty_module_permissions_are_enforced_by_admin_routes(monkeypatch):
    department_id = uuid4()
    actor = UserResponse(
        id=uuid4(),
        username="faculty-test",
        email="faculty@example.test",
        role="faculty_admin",
        department_id=department_id,
        allowed_department_ids=[department_id],
        faculty_permissions=[],
    )
    count_drafts = AsyncMock(return_value=3)
    monkeypatch.setattr(article_service, "count_my_drafts", count_drafts)

    api = FastAPI()
    setup_exception_handlers(api)
    api.include_router(article_router, prefix="/articles")
    api.include_router(department_router, prefix="/departments")
    api.include_router(gallery_router, prefix="/galleries")
    api.include_router(staff_router, prefix="/staffs")
    api.dependency_overrides[get_current_user] = lambda: actor
    api.dependency_overrides[get_db] = object

    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
        for path in ("/articles/drafts/count", f"/departments/{department_id}", "/galleries", "/staffs"):
            response = await client.get(path)
            assert response.status_code == 403, (path, response.text)
        count_drafts.assert_not_awaited()

        actor.faculty_permissions = ["article"]
        response = await client.get("/articles/drafts/count")
        assert response.status_code == 200
        assert response.json() == {"count": 3}
        assert (await client.get("/staffs")).status_code == 403

        actor.faculty_permissions = None
        assert (await client.get("/articles/drafts/count")).status_code == 200
