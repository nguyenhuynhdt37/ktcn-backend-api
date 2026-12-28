"""Exercise real article routes/services with in-memory persistence doubles only."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

# Register relationship targets without importing app.main or starting services.
import app.modules.academic_title.models  # noqa: F401
import app.modules.degree.models  # noqa: F401
import app.modules.department.models  # noqa: F401
import app.modules.gallery.models  # noqa: F401
import app.modules.position.models  # noqa: F401
import app.modules.program.models  # noqa: F401
import app.modules.staff.models  # noqa: F401

from app.core.database import get_db
from app.core.exceptions import setup_exception_handlers
from app.modules.article.models import ArticleStatus
from app.modules.article.routers.admin import router
from app.modules.article.schemas.admin import TranslationItemResponse
from app.modules.article.service import article_service
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schemas import UserResponse


@pytest.fixture
def article_api(monkeypatch):
    owner_id, department_id = uuid.uuid4(), uuid.uuid4()
    translation = SimpleNamespace(
        **TranslationItemResponse(
            title="Private draft", content="<p>Unpublished private text.</p>"
        ).model_dump(),
        language=SimpleNamespace(code="vi"),
    )
    article = SimpleNamespace(
        id=uuid.uuid4(), author_id=owner_id, department_id=department_id,
        category_id=uuid.uuid4(), program_id=None, article_type="news",
        # The UI saves private drafts with the selected publication status intact.
        status=ArticleStatus.PUBLISHED, is_draft=True, is_pinned=False,
        published_at=None, publish_at=None, expire_at=None, deleted_at=None,
        last_edited_at=None, created_at=datetime.now(UTC),
        thumbnail_object_key=None, cover_object_key=None,
        category=None, author=None, tags=[], translations=[translation],
    )
    result = Mock()
    result.scalars.return_value.first.return_value = article
    result.scalars.return_value.all.return_value = [article]
    db = SimpleNamespace(
        execute=AsyncMock(return_value=result), add=Mock(), expire=Mock(),
        flush=AsyncMock(), commit=AsyncMock(),
    )
    monkeypatch.setattr("app.modules.audit.service.log_action", AsyncMock())
    monkeypatch.setattr(article_service, "_trigger_article_publish_notification", AsyncMock())
    app = FastAPI()
    setup_exception_handlers(app)
    app.include_router(router, prefix="/articles")
    app.dependency_overrides[get_db] = lambda: db

    def authenticate(role, *, owner=False, same_department=True):
        user = UserResponse(
            id=owner_id if owner else uuid.uuid4(), username="draft-reviewer",
            email="draft-reviewer@example.test", full_name="Draft Reviewer",
            role=role, roles=[role], is_admin=role in ("admin", "super_admin"),
            department_id=department_id if same_department else uuid.uuid4(),
            allowed_department_ids=[department_id] if same_department else [],
        )
        app.dependency_overrides[get_current_user] = lambda: user

    return app, article, db, authenticate


@pytest.mark.parametrize("method,body", [("GET", None), ("PUT", {})])
@pytest.mark.parametrize("role,owner", [
    ("collaborator", True), ("faculty_admin", True),
    ("admin", False), ("super_admin", False),
])
async def test_owner_and_admin_can_read_and_update_private_draft(
    article_api, method, body, role, owner
):
    app, article, _, authenticate = article_api
    authenticate(role, owner=owner)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.request(method, f"/articles/{article.id}", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["is_draft"] is True


@pytest.mark.parametrize("method,suffix,body", [
    ("GET", "", None),
    ("PUT", "", {}),
    ("PUT", "", {"status": "PUBLISHED", "is_draft": False}),
    ("PATCH", "/attributes", {}),
    ("PATCH", "/archive", None),
    ("PATCH", "/publish", None),
    ("POST", "/restore", None),
    ("DELETE", "", None),
])
async def test_faculty_cannot_read_or_mutate_others_private_draft_in_own_department(
    article_api, method, suffix, body
):
    app, article, db, authenticate = article_api
    authenticate("faculty_admin")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.request(
            method, f"/articles/{article.id}{suffix}", json=body
        )
    assert response.status_code == 403, response.text
    db.commit.assert_not_awaited()
    db.add.assert_not_called()
    assert article.is_draft is True


@pytest.mark.parametrize("method", ["GET", "PUT"])
@pytest.mark.parametrize("role,same_department,expected", [
    ("faculty_admin", True, 200),
    ("faculty_admin", False, 403),
    ("collaborator", True, 403),
])
async def test_submitted_article_keeps_existing_owner_and_faculty_scope(
    article_api, method, role, same_department, expected
):
    app, article, _, authenticate = article_api
    article.is_draft = False
    authenticate(role, same_department=same_department)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.request(method, f"/articles/{article.id}", json={})
    assert response.status_code == expected, response.text


@pytest.mark.parametrize("action", ["archive", "publish", "delete", "restore"])
async def test_faculty_bulk_actions_skip_others_private_drafts(article_api, action):
    app, article, db, authenticate = article_api
    authenticate("faculty_admin")
    if action == "publish":
        article.status = ArticleStatus.ARCHIVED
    if action == "restore":
        article.deleted_at = datetime.now(UTC)
    before = (article.status, article.is_draft, article.deleted_at)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.put("/articles/bulk-status", json={
            "article_ids": [str(article.id)], "action": action,
        })
    assert response.status_code == 200, response.text
    assert response.json()["success_count"] == 0
    assert response.json()["failed_ids"] == [str(article.id)]
    assert (article.status, article.is_draft, article.deleted_at) == before
    db.add.assert_not_called()


@pytest.mark.parametrize("role", ["collaborator", "faculty_admin"])
async def test_owner_can_still_publish_own_private_draft(article_api, role):
    app, article, _, authenticate = article_api
    authenticate(role, owner=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.put(f"/articles/{article.id}", json={
            "status": "PUBLISHED", "is_draft": False,
        })
    assert response.status_code == 200, response.text
    assert response.json()["is_draft"] is False
    assert response.json()["status"] == "PUBLISHED"
