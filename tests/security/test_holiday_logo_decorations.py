"""Holiday decoration settings contract through the real offline settings API."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from app.core.database import get_db
from app.modules.auth.dependencies import require_admin
from app.modules.setting.routers import admin_router, portal_router
from app.modules.setting.schemas import SpecialEffectConfig

THEMES = ("tet", "noel", "teachers_day", "celebration")
KEY = "files/0123456789abcdef0123456789abcdef"


@pytest.fixture
def settings_api(monkeypatch):
    stored = SimpleNamespace(value={}, group_name="appearance")
    result = Mock(scalar_one_or_none=Mock(return_value=stored))
    db = SimpleNamespace(
        execute=AsyncMock(return_value=result),
        add=Mock(),
        flush=AsyncMock(),
        commit=AsyncMock(),
    )
    monkeypatch.setattr("app.modules.setting.routers.log_action", AsyncMock())
    monkeypatch.setattr(
        "app.modules.chatbot.routers.invalidate_knowledge_cache", AsyncMock()
    )
    app = FastAPI()
    app.include_router(admin_router, prefix="/admin/settings")
    app.include_router(portal_router, prefix="/portal/settings")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(
        id=uuid.uuid4(), username="settings-admin"
    )
    return app, db, stored


def test_old_holiday_payload_defaults_to_independent_empty_decoration_maps():
    old = SpecialEffectConfig(mode="manual", effect_type="noel")
    assert old.logo_decorations == {}
    old.logo_decorations["noel"] = KEY
    assert SpecialEffectConfig().logo_decorations == {}


@pytest.mark.parametrize("theme", THEMES)
def test_uploaded_media_key_roundtrips_for_each_theme(theme):
    config = SpecialEffectConfig(logo_decorations={theme: f"  {KEY}  "})
    decoded = SpecialEffectConfig.model_validate_json(config.model_dump_json())
    assert decoded.logo_decorations == {theme: KEY}


def test_decoration_key_limit_applies_after_trimming():
    key = "files/" + "a" * 506
    assert SpecialEffectConfig(
        logo_decorations={"tet": f" {key} "}
    ).logo_decorations == {"tet": key}
    with pytest.raises(ValidationError):
        SpecialEffectConfig(logo_decorations={"tet": key + "a"})


async def test_all_themes_persist_as_json_and_reach_admin_and_portal(settings_api):
    app, _, stored = settings_api
    decorations = {theme: f"files/{uuid.uuid4().hex}" for theme in THEMES}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.put(
            "/admin/settings",
            json={
                "special_effect": {"mode": "manual", "logo_decorations": decorations},
                "header_logo_object_key": KEY,
            },
        )
        assert response.status_code == 200, response.text
        assert stored.value["special_effect"]["logo_decorations"] == decorations
        for endpoint in ("/admin/settings", "/portal/settings"):
            result = await client.get(endpoint)
            assert result.status_code == 200, result.text
            assert result.json()["special_effect"]["logo_decorations"] == decorations
            assert result.json()["header_logo_object_key"] == KEY
    # The stored document stays compatible with the existing JSON setting column.
    assert (
        json.loads(json.dumps(stored.value))["special_effect"]["logo_decorations"]
        == decorations
    )


async def test_null_and_blank_clear_one_theme_and_empty_map_clears_all(settings_api):
    app, _, stored = settings_api
    stored.value = {"special_effect": {"logo_decorations": {"noel": KEY, "tet": KEY}}}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.put(
            "/admin/settings",
            json={
                "special_effect": {"logo_decorations": {"noel": None, "tet": "   "}},
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["special_effect"]["logo_decorations"] == {
            "noel": None,
            "tet": None,
        }
        response = await client.put(
            "/admin/settings",
            json={
                "special_effect": {"logo_decorations": {}},
            },
        )
        assert response.status_code == 200, response.text
        assert stored.value["special_effect"]["logo_decorations"] == {}


@pytest.mark.parametrize("payload", [{}, {"special_effect": {"mode": "manual"}}])
async def test_older_clients_do_not_erase_saved_decorations(settings_api, payload):
    app, _, stored = settings_api
    stored.value = {"special_effect": {"logo_decorations": {"noel": KEY}}}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.put("/admin/settings", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["special_effect"]["logo_decorations"] == {"noel": KEY}


@pytest.mark.parametrize(
    "decorations",
    [
        None,
        [],
        {"unknown_theme": KEY},
        {"noel": 123},
        {"noel": True},
        {"noel": {"key": KEY}},
        {"noel": "a" * 513},
        *(
            {"noel": key}
            for key in (
                "https://example.test/tree.png",
                "//example.test/tree.png",
                "/images/tree.png",
                "data:image/png;base64,abc",
                "javascript:alert(1)",
                "<script>alert(1)</script>",
                "../files/tree",
                "files/../tree",
                "files/./tree",
                "files//tree",
                "files/tree/",
                "files\\tree",
                "files/%2e%2e/tree",
                "files/tree?x=1",
                "files/tree#frag",
                'files/tree";color:red',
                "files/tree'",
                "url(files/tree)",
                "files/tr ee",
                "files/\x00tree",
                "\tfiles/tree",
                "files/tree\n",
                "files/\x7ftree",
            )
        ),
    ],
)
async def test_invalid_decoration_maps_are_http_422_before_persistence(
    settings_api, decorations
):
    app, db, _ = settings_api
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.put(
            "/admin/settings",
            json={
                "special_effect": {"logo_decorations": decorations},
            },
        )
    assert response.status_code == 422, response.text
    db.execute.assert_not_awaited()
    db.flush.assert_not_awaited()
