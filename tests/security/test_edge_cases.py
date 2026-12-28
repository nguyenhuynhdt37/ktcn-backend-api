"""Tình huống khó gặp tìm thấy khi rà bảo mật: dữ liệu lạ, dò tài khoản, ẩn hiện nội dung."""
import io
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.exceptions import BadRequestException, UnauthorizedException
from app.core.security import create_access_token, decode_access_token
from app.modules.article.models import Article
from app.modules.article.service import ArticleService
from app.modules.auth import service as auth_module
from app.modules.auth.dependencies import is_token_stale
from app.modules.auth.schemas import UserLogin
from app.modules.auth.service import AuthService
from app.modules.media.service import is_active_content_type, sanitize_image_metadata
from app.modules.menu.models import MenuItemTargetType
from app.modules.menu.service import MenuService
from app.modules.menu.target_resolver import TargetInfo, _article_status

pytestmark = pytest.mark.asyncio
PORTAL = "/api/v1/portal"


@pytest.mark.parametrize(
    "path",
    [
        "/articles?search=%00",
        "/articles/%00",
        "/articles?page=99999999999999999999",
        "/categories/%00/articles",
        "/menus/%00/tree",
        "/tags?search=%00",
        "/departments/%00",
        "/documents?page=99999999999999999999",
    ],
)
async def test_values_postgres_rejects_are_client_errors(client, path):
    response = await client.get(PORTAL + path)
    assert response.status_code in (400, 404)
    assert response.json()["success"] is False


async def test_login_checks_a_password_even_for_unknown_users(monkeypatch):
    checked = []
    monkeypatch.setattr(
        auth_module, "verify_password", lambda plain, hashed: checked.append(hashed) or False
    )
    async with SessionLocal() as db:
        with pytest.raises(UnauthorizedException):
            await AuthService().authenticate(
                db, UserLogin(username=f"khong-co-{uuid.uuid4().hex}", password="x"), "::1", None
            )
    assert len(checked) == 1 and checked[0].startswith("$2")


async def test_token_issued_just_before_a_password_change_is_stale():
    old = decode_access_token(create_access_token("u"))["iat"]
    time.sleep(0.002)
    user = SimpleNamespace(password_changed_at=datetime.now(UTC))
    time.sleep(0.002)
    new = decode_access_token(create_access_token("u"))["iat"]
    assert is_token_stale(user, old) and not is_token_stale(user, new)


def _node(status=None, type_="ARTICLE", children=(), is_visible=True):
    info = TargetInfo(id="1", type=type_, name="x", status=status) if status else None
    return SimpleNamespace(
        target_info=info, target_type=type_, target_id="1", has_link=True, children=list(children),
        is_visible=is_visible,
    )


async def test_public_menu_drops_unreachable_targets():
    parent = _node("EXPIRED", children=[_node("PUBLISHED"), _node("DRAFT")])
    nodes = MenuService()._public_nodes(
        [
            parent,
            _node("HIDDEN", "CATEGORY"),
            _node("INACTIVE", "CATEGORY"),
            _node("INACTIVE", "DEPARTMENT"),
            _node(),
            _node(is_visible=False, children=[_node("PUBLISHED")]),
        ]
    )
    assert nodes[0] is parent and not parent.has_link and len(parent.children) == 1
    assert [n.target_info and n.target_info.type for n in nodes[1:]] == ["CATEGORY", None]


async def test_inactive_tag_is_not_public(client, monkeypatch):
    from app.modules.tag.routers import portal

    tag = SimpleNamespace(is_active=False)

    async def fake_get(*args, **kwargs):
        return tag

    monkeypatch.setattr(portal.tag_service, "get_tag_by_id", fake_get)
    assert (await client.get(f"{PORTAL}/tags/{uuid.uuid4()}")).status_code == 404


async def test_menu_article_status_matches_what_readers_see():
    now = datetime.now(UTC)
    base = {"status": "PUBLISHED", "is_draft": False, "publish_at": now, "expire_at": None}
    status = lambda **k: _article_status(SimpleNamespace(**{**base, **k}))  # noqa: E731
    assert status() == "PUBLISHED"
    assert status(is_draft=True) == "DRAFT"
    assert status(expire_at=now - timedelta(days=1)) == "EXPIRED"
    assert status(publish_at=now + timedelta(days=1)) == "SCHEDULED"


async def test_menu_target_and_url_rules():
    target_id = uuid.uuid4()
    assert MenuService._consistent_target_id(MenuItemTargetType.EXTERNAL_LINK, target_id) is None
    with pytest.raises(BadRequestException):
        MenuService._consistent_target_id(MenuItemTargetType.CATEGORY, None)
    for url in ("javascript:alert(1)", " java\nscript:alert(1)", "data:text/html,x"):
        with pytest.raises(BadRequestException):
            MenuService._validate_external_urls({"vi": SimpleNamespace(external_url=url)})
    for url in (None, "", "/lien-he", "#a", "https://a.vn/x:y", "tel:0238", "//a.vn"):
        MenuService._validate_external_urls({"vi": SimpleNamespace(external_url=url)})


async def test_view_count_is_added_in_the_database():
    async with SessionLocal() as db, SessionLocal() as other:
        article = await db.scalar(select(Article).limit(1))
        if article is None:
            pytest.skip("Database chưa có bài viết")
        same = await other.get(Article, article.id)
        before, updated_at = article.view_count, article.updated_at
        await ArticleService._count_view(db, article)
        await ArticleService._count_view(other, same)
        await db.refresh(article)
        assert (article.view_count, article.updated_at) == (before + 2, updated_at)


async def test_eps_disguised_as_an_image_is_not_opened(monkeypatch):
    from PIL import EpsImagePlugin

    monkeypatch.setattr(
        EpsImagePlugin, "Ghostscript", lambda *a, **k: pytest.fail("Đã chạy PostScript")
    )
    eps = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 9 9\n%%EndComments\nshowpage\n%%EOF\n"
    with pytest.raises(Exception, match="cannot identify"):
        sanitize_image_metadata(eps)


@pytest.mark.parametrize("image_format", ["JPEG", "WEBP", "PNG"])
async def test_uploaded_images_keep_their_format_and_lose_exif(image_format):
    exif = Image.Exif()
    exif[0x0112], exif[0x010F] = 6, "May anh"  # xoay 90 độ, tên máy
    source = io.BytesIO()
    Image.new("RGB", (40, 20), "red").save(source, image_format, exif=exif)
    content, width, height = sanitize_image_metadata(source.getvalue())
    result = Image.open(io.BytesIO(content))
    assert (result.format, width, height) == (image_format, 20, 40)
    assert not result.getexif()


async def test_animated_gif_keeps_its_frames():
    frames = [Image.new("RGB", (10, 10), color) for color in ("red", "green", "blue")]
    source = io.BytesIO()
    frames[0].save(source, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    content, *_ = sanitize_image_metadata(source.getvalue())
    result = Image.open(io.BytesIO(content))
    assert (result.n_frames, result.info["loop"], result.info["duration"]) == (3, 0, 100)


async def test_malformed_content_type_is_refused():
    assert is_active_content_type("image/png\r\nx: 1")
    assert not is_active_content_type("image/png; charset=utf-8")
    assert not is_active_content_type(
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )


@pytest.mark.parametrize(
    "path",
    [
        "/staffs?search=Nguyễn&sort_by=sort_order",
        "/staffs?search=Nguyễn&sort_by=full_name&order=desc",
        "/positions?search=a&sort_by=name",
        "/positions?sort_by=name&order=desc",
        "/departments?search=a&sort_by=name",
        "/departments?sort_by=name&order=desc",
    ],
)
async def test_admin_lists_can_search_and_sort_together(client, admin_headers, path):
    response = await client.get(f"/api/v1/admin{path}", headers=admin_headers)
    assert response.status_code == 200, response.text
