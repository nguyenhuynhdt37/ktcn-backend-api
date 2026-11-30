"""Isolated contract tests; all persistence and HTTP calls stay in process."""

import json
import uuid
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.dialects.postgresql.dml import Insert

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import setup_exception_handlers
from app.modules.auth.dependencies import get_current_user
from app.modules.setting.chrome_defaults import default_layout
from app.modules.setting.chrome_schemas import ChromeLayout
from app.modules.setting.models import Setting
from app.modules.setting.routers import admin_router, portal_router
from app.modules.setting.schemas import SiteSettingsPayload
from app.modules.setting.service import SettingService

TYPES = {
    "brand",
    "logo",
    "image",
    "navigation",
    "search",
    "language_switcher",
    "contact",
    "link",
    "links",
    "text",
    "button",
    "social",
    "copyright",
    "statistics",
    "divider",
    "spacer",
}
ALLOWED = {
    "topbar": {"contact", "link", "language_switcher", "text", "button", "social"},
    "brandbar": {
        "brand",
        "logo",
        "image",
        "search",
        "button",
        "text",
        "contact",
        "language_switcher",
        "link",
    },
    "navbar": {"navigation", "button", "link"},
    "columns": {
        "logo",
        "image",
        "text",
        "contact",
        "links",
        "social",
        "button",
        "link",
        "divider",
        "spacer",
        "search",
        "language_switcher",
        "statistics",
    },
    "bottom": {
        "copyright",
        "links",
        "link",
        "text",
        "social",
        "language_switcher",
        "button",
    },
}
ADMIN = "/api/v1/admin/settings"
PORTAL = "/api/v1/portal/settings/chrome"


def layout(kind="columns", block_type="text"):
    zones = [{"id": "zone", "blocks": [{"id": "block", "type": block_type}]}]
    if kind in ("topbar", "brandbar"):
        zones.append({"id": "end", "blocks": []})
    return {
        "version": 1,
        "slot": "header" if kind in ("topbar", "brandbar", "navbar") else "footer",
        "rows": [{"id": "row", "kind": kind, "zones": zones}],
    }


def first_block(data):
    return data["rows"][0]["zones"][0]["blocks"][0]


@pytest.mark.parametrize("slot", ["header", "footer"])
def test_defaults_match_shared_fixture_and_are_publishable(slot):
    fixture = json.loads(
        Path(__file__).with_name("chrome_default_layouts.json").read_text("utf-8")
    )
    result = default_layout(slot)
    assert result.model_dump(mode="json") == fixture[slot]
    result.validate_publish()
    assert default_layout(slot) is not result
    for row in result.rows:
        assert row.background is row.color is row.padding_y is None
        for zone in row.zones:
            assert zone.width is None
            for block in zone.blocks:
                for field in (
                    "align",
                    "color",
                    "background",
                    "font_size",
                    "spacing",
                    "width",
                ):
                    assert getattr(block, field) is None
                assert not block.hidden_desktop and not block.hidden_tablet
                assert block.hidden_mobile == (block.id == "h-webmail")


@pytest.mark.parametrize("kind", ALLOWED)
@pytest.mark.parametrize("block_type", sorted(TYPES | {"html", "unknown"}))
def test_block_types_per_row(kind, block_type):
    data = layout(kind, block_type)
    if block_type in ALLOWED[kind]:
        ChromeLayout.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            ChromeLayout.model_validate(data)


BAD_URLS = [
    "javascript:alert(1)",
    "data:image/png,x",
    "//evil.example/x",
    "https://example.com/\n",
    "java\tscript:x",
    "/\\evil.example",
    "ftp://example.com",
    "\x00/path",
    "/x\x7f",
]


@pytest.mark.parametrize("url", BAD_URLS)
@pytest.mark.parametrize("field", ["href", "links", "image_object_key"])
def test_rejects_unsafe_urls_before_normalization(url, field):
    data = layout()
    first_block(data)[field] = (
        url if field != "links" else [{"label_vi": "", "label_en": "", "href": url}]
    )
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "#anchor",
        "/path",
        "https://example.com",
        "HTTP://example.com",
        "mailto:a@b.test",
        "tel:123",
    ],
)
def test_accepts_link_urls(url):
    data = layout()
    first_block(data).update(
        href=url, links=[{"label_vi": "VI", "label_en": "EN", "href": url}]
    )
    assert ChromeLayout.model_validate(data).rows[0].zones[0].blocks[0].href == url


@pytest.mark.parametrize(
    "url", [None, "", "images/logo.png", "/path", "https://example.com/logo.png"]
)
def test_accepts_image_keys(url):
    data = layout()
    first_block(data)["image_object_key"] = url
    ChromeLayout.model_validate(data)


@pytest.mark.parametrize(
    "field,url",
    [
        ("href", "relative/path"),
        ("links", "relative/path"),
        ("image_object_key", "mailto:a@b.test"),
        ("image_object_key", "tel:123"),
    ],
)
def test_distinguishes_link_and_image_urls(field, url):
    data = layout()
    first_block(data)[field] = (
        url if field != "links" else [{"label_vi": "", "label_en": "", "href": url}]
    )
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize("target", ["layout", "row", "zone", "block", "link"])
def test_unknown_fields_are_forbidden_everywhere(target):
    data = layout()
    block = first_block(data)
    block["links"] = [{"label_vi": "", "label_en": "", "href": ""}]
    objects = {
        "layout": data,
        "row": data["rows"][0],
        "zone": data["rows"][0]["zones"][0],
        "block": block,
        "link": block["links"][0],
    }
    objects[target]["unknown"] = "x"
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize("target", ["row", "zone", "block"])
@pytest.mark.parametrize("identifier", ["", "bad space", "bad.dot", "x" * 81])
def test_identifier_format(target, identifier):
    data = layout()
    objects = {
        "row": data["rows"][0],
        "zone": data["rows"][0]["zones"][0],
        "block": first_block(data),
    }
    objects[target]["id"] = identifier
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize(
    "target,duplicate", [("row", "zone"), ("zone", "block"), ("block", "row")]
)
def test_ids_are_unique_across_all_levels(target, duplicate):
    data = layout()
    objects = {
        "row": data["rows"][0],
        "zone": data["rows"][0]["zones"][0],
        "block": first_block(data),
    }
    objects[target]["id"] = duplicate
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize(
    "kind,count",
    [
        ("topbar", 1),
        ("brandbar", 3),
        ("navbar", 2),
        ("bottom", 2),
        ("columns", 0),
        ("columns", 5),
    ],
)
def test_zone_counts(kind, count):
    data = layout(kind, next(iter(ALLOWED[kind])))
    data["rows"][0]["zones"] = [{"id": f"z{i}", "blocks": []} for i in range(count)]
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


def test_row_kinds_order_and_counts():
    for slot, kinds in [
        ("header", ["columns"]),
        ("footer", ["navbar"]),
        ("header", ["topbar", "topbar"]),
        ("header", ["navbar", "topbar"]),
        ("footer", ["columns"] * 4),
        ("footer", ["bottom"] * 3),
        ("footer", ["columns"] * 9),
    ]:
        rows = []
        for i, kind in enumerate(kinds):
            row = layout(kind, next(iter(ALLOWED[kind])))["rows"][0]
            row["id"] = f"r{i}"
            for j, zone in enumerate(row["zones"]):
                zone.update(id=f"z{i}-{j}", blocks=[])
            rows.append(row)
        with pytest.raises(ValidationError):
            ChromeLayout.model_validate({"version": 1, "slot": slot, "rows": rows})


@pytest.mark.parametrize(
    "singleton,kind",
    [
        ("navigation", "navbar"),
        ("search", "columns"),
        ("language_switcher", "columns"),
        ("brand", "brandbar"),
    ],
)
def test_singleton_blocks(singleton, kind):
    data = layout(kind, singleton)
    data["rows"][0]["zones"][0]["blocks"].append({"id": "second", "type": singleton})
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize("count", [21, 61])
def test_block_limits(count):
    data = layout()
    zones = [
        {
            "id": f"z{i}",
            "blocks": [{"id": f"b{i}-{j}", "type": "text"} for j in range(n)],
        }
        for i, n in enumerate([count] if count == 21 else [20, 20, 20, 1])
    ]
    data["rows"][0]["zones"] = zones
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


def test_serialized_byte_limit_and_draft_only_empty_layout():
    empty = ChromeLayout.model_validate({"version": 1, "slot": "footer", "rows": []})
    with pytest.raises(ValueError):
        empty.validate_publish()
    data = layout()
    data["rows"][0]["zones"][0]["blocks"] = []
    with pytest.raises(ValueError):
        ChromeLayout.model_validate(data).validate_publish()
    data["rows"][0]["zones"] = [
        {
            "id": f"z{i}",
            "blocks": [
                {"id": f"b{i}-{j}", "type": "text", "text_vi": "\u1ec7" * 2000}
                for j in range(20)
            ],
        }
        for i in range(2)
    ]
    with pytest.raises(ValidationError, match="100 KB"):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize(
    "field,value",
    [
        ("title_vi", "x" * 256),
        ("title_en", "x" * 256),
        ("text_vi", "x" * 2001),
        ("text_en", "x" * 2001),
        ("href", "/" + "x" * 500),
        ("image_object_key", "x" * 513),
        ("image_alt_vi", "x" * 256),
        ("image_alt_en", "x" * 256),
        ("icon", "bad"),
        ("source", "bad"),
        ("menu_index", -1),
        ("menu_index", 21),
        ("item_limit", 0),
        ("item_limit", 21),
        ("font_size", 9),
        ("font_size", 49),
        ("spacing", -1),
        ("spacing", 65),
        ("width", 23),
        ("width", 601),
        ("color", "#fff"),
        ("background", "red"),
        ("align", "justify"),
        ("contact_items", ["phone", "phone"]),
        ("contact_items", ["unknown"]),
        ("hidden_tablet", "false"),
        ("links", [{"label_vi": "", "label_en": "", "href": ""}] * 31),
        ("links", [{"label_vi": "x" * 151, "label_en": "", "href": ""}]),
    ],
)
def test_block_field_limits(field, value):
    data = layout()
    first_block(data)[field] = value
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize(
    "target,field,value",
    [
        ("layout", "version", 2),
        ("layout", "slot", "other"),
        ("row", "padding_y", -1),
        ("row", "padding_y", 97),
        ("row", "color", "#fff"),
        ("zone", "width", 0),
        ("zone", "width", 13),
    ],
)
def test_layout_row_and_zone_fields(target, field, value):
    data = layout()
    objects = {
        "layout": data,
        "row": data["rows"][0],
        "zone": data["rows"][0]["zones"][0],
    }
    objects[target][field] = value
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


def test_text_is_kept_as_plain_text_and_visibility_is_independent():
    data = layout()
    first_block(data).update(text_vi="<script>text only</script>", hidden_tablet=True)
    block = ChromeLayout.model_validate(data).rows[0].zones[0].blocks[0]
    assert block.text_vi == "<script>text only</script>"
    assert block.hidden_tablet and not block.hidden_desktop and not block.hidden_mobile


class MemorySession:
    """Transactional fake; only SQL construction uses SQLAlchemy, never an engine."""

    def __init__(self):
        self.rows = {}
        self.audits = []
        self.statements = []
        self.snapshot = None
        self.commits = self.rollbacks = self.flushes = 0
        self.fail = None

    async def execute(self, statement):
        if self.snapshot is None:
            self.snapshot = (deepcopy(self.rows), list(self.audits))
        sql = str(statement.compile(dialect=dialect()))
        self.statements.append(sql)
        params = statement.compile().params
        if isinstance(statement, Insert):
            key = params["key"]
            self.rows.setdefault(
                key,
                SimpleNamespace(
                    key=key,
                    value=deepcopy(params["value"]),
                    group_name=params["group_name"],
                ),
            )
            return None
        keys = params["key_1"]
        if isinstance(keys, str):
            items = [self.rows[keys]] if keys in self.rows else []
        else:
            items = [self.rows[key] for key in keys if key in self.rows]
        return SimpleNamespace(
            scalar_one_or_none=lambda: items[0] if items else None,
            scalar_one=lambda: items[0],
            scalars=lambda: SimpleNamespace(all=lambda: items),
        )

    def add(self, obj):
        if isinstance(obj, Setting):
            self.rows[obj.key] = obj
        else:
            self.audits.append(obj)

    async def flush(self):
        self.flushes += 1
        if self.fail == "flush" or self.fail == "audit" and self.flushes % 2 == 0:
            raise RuntimeError("injected write failure")

    async def commit(self):
        if self.fail == "commit":
            raise RuntimeError("injected commit failure")
        self.commits += 1
        self.snapshot = None

    async def rollback(self):
        self.rollbacks += 1
        if self.snapshot is not None:
            self.rows, self.audits = self.snapshot
            self.snapshot = None


@pytest.fixture
def api():
    session = MemorySession()
    app = FastAPI()
    setup_exception_handlers(app)
    app.include_router(admin_router, prefix=ADMIN)
    app.include_router(portal_router, prefix="/api/v1/portal/settings")

    async def fake_db():
        yield session

    app.dependency_overrides[get_db] = fake_db
    actor = SimpleNamespace(id=uuid.uuid4(), username="chrome-admin", is_admin=True)
    return SimpleNamespace(app=app, db=session, actor=actor)


@pytest.fixture
def admin_api(api):
    api.app.dependency_overrides[get_current_user] = lambda: api.actor
    return api


@pytest.fixture
def client(admin_api):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=admin_api.app), base_url="http://testserver"
    )


def routes():
    return [
        ("GET", ADMIN, None),
        ("PUT", ADMIN, {}),
        *[
            (method, f"{ADMIN}/chrome/{slot}{suffix}", body)
            for slot in ("header", "footer")
            for method, suffix, body in [
                ("GET", "", None),
                (
                    "PUT",
                    "/draft",
                    {
                        "expected_revision": 0,
                        "layout": default_layout(slot).model_dump(),
                    },
                ),
                ("POST", "/publish", {"expected_revision": 0}),
                ("POST", "/restore", {"expected_revision": 0, "version": 1}),
                ("POST", "/unpublish", {"expected_revision": 0}),
            ]
        ],
    ]


@pytest.mark.parametrize("method,path,body", routes())
@pytest.mark.parametrize("authenticated,status", [(False, 401), (True, 403)])
async def test_admin_routes_require_admin(
    api, method, path, body, authenticated, status
):
    if authenticated:
        api.actor.is_admin = False
        api.app.dependency_overrides[get_current_user] = lambda: api.actor
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api.app), base_url="http://testserver"
    ) as ac:
        response = await ac.request(method, path, json=body)
    assert response.status_code == status
    assert response.headers["cache-control"] == "private, no-store"
    assert not api.db.statements


async def save(client, slot="header", revision=0, data=None):
    return await client.put(
        f"{ADMIN}/chrome/{slot}/draft",
        json={
            "expected_revision": revision,
            "layout": data if data is not None else default_layout(slot).model_dump(),
        },
    )


async def publish(client, revision, slot="header"):
    return await client.post(
        f"{ADMIN}/chrome/{slot}/publish", json={"expected_revision": revision}
    )


async def test_initial_state_defaults_and_portal_do_not_expose_drafts(
    client, admin_api
):
    async with client:
        initial = await client.get(f"{ADMIN}/chrome/header")
        assert initial.status_code == 200
        state = initial.json()
        assert state["revision"] == 0 and state["draft"] is None
        assert state["published"] is None and state["versions"] == []
        assert state["published_version"] is None and state["updated_at"] is None
        assert set(state) == {
            "slot",
            "revision",
            "draft",
            "published",
            "published_version",
            "default_layout",
            "versions",
            "updated_at",
            "updated_by",
        }
        assert state["default_layout"] == default_layout("header").model_dump()
        assert (await client.get(PORTAL)).json() == {"header": None, "footer": None}
        saved = await save(client)
        assert saved.status_code == 200
        assert saved.json()["revision"] == 1
        assert saved.json()["updated_by"] == admin_api.actor.username
        assert (await client.get(PORTAL)).json() == {"header": None, "footer": None}
        assert (await publish(client, 1)).status_code == 200
        data = (await client.get(PORTAL)).json()
        assert data == {"header": saved.json()["draft"], "footer": None}
        assert (
            await save(client, revision=2, data=layout("topbar"))
        ).status_code == 200
        assert (await client.get(PORTAL)).json() == data


async def test_stale_revisions_rejected_on_all_writes(client, admin_api):
    async with client:
        assert (await save(client)).status_code == 200
        before = deepcopy(admin_api.db.rows["chrome_builder:header"].value)
        for method, suffix, body in [
            ("PUT", "draft", {"layout": default_layout("header").model_dump()}),
            ("POST", "publish", {}),
            ("POST", "restore", {"version": 1}),
            ("POST", "unpublish", {}),
        ]:
            response = await client.request(
                method,
                f"{ADMIN}/chrome/header/{suffix}",
                json={"expected_revision": 0, **body},
            )
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "CHROME_REVISION_CONFLICT"
            assert response.headers["cache-control"] == "private, no-store"
            assert admin_api.db.rows["chrome_builder:header"].value == before
        assert len(admin_api.db.audits) == 1


async def test_publish_without_draft_and_restore_unknown_version(client, admin_api):
    async with client:
        response = await publish(client, 0)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "CHROME_NO_DRAFT"
        response = await client.post(
            f"{ADMIN}/chrome/header/restore",
            json={"expected_revision": 0, "version": 99},
        )
        assert response.status_code == 404
        assert not admin_api.db.rows and not admin_api.db.audits


@pytest.mark.parametrize(
    "invalid", ["empty", "url", "slot", "unknown", "brackets", "http_host", "utf16"]
)
async def test_publish_revalidates_stored_draft_without_changing_publication(
    client, admin_api, invalid
):
    async with client:
        assert (await save(client)).status_code == 200
        assert (await publish(client, 1)).status_code == 200
        stored = admin_api.db.rows["chrome_builder:header"].value
        broken = deepcopy(stored["draft"])
        if invalid == "empty":
            broken["rows"] = []
        elif invalid == "url":
            first_block(broken)["href"] = "javascript:x"
        elif invalid == "slot":
            broken = default_layout("footer").model_dump()
        elif invalid == "brackets":
            first_block(broken)["href"] = "/khoa/[abc]"
        elif invalid == "http_host":
            first_block(broken)["href"] = "https://"
        elif invalid == "utf16":
            first_block(broken)["title_vi"] = "\U0001f642" * 128
        else:
            broken["unknown"] = True
        stored["draft"] = broken
        before = deepcopy(stored)
        response = await publish(client, 2)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
        assert admin_api.db.rows["chrome_builder:header"].value == before
        assert len(admin_api.db.audits) == 2
        assert (await client.get(PORTAL)).json()["header"] == before["published"]


async def test_restore_changes_draft_only_and_versions_are_immutable(client, admin_api):
    async with client:
        await save(client)
        original_reference = admin_api.db.rows["chrome_builder:header"].value
        first = (await publish(client, 1)).json()
        assert "published" not in original_reference
        assert first["versions"][0]["layout"] == first["published"]
        await save(client, revision=2, data=layout("topbar"))
        second = (await publish(client, 3)).json()
        restored = await client.post(
            f"{ADMIN}/chrome/header/restore",
            json={"expected_revision": 4, "version": 1},
        )
        assert restored.status_code == 200
        result = restored.json()
        assert result["revision"] == 5
        assert result["draft"] == first["published"]
        assert result["published"] == second["published"]
        assert result["published_version"] == 2
        assert result["versions"] == second["versions"]
        assert (await client.get(PORTAL)).json()["header"] == second["published"]
        assert [entry.action for entry in admin_api.db.audits] == [
            "CHROME_DRAFT_SAVED",
            "CHROME_PUBLISHED",
            "CHROME_DRAFT_SAVED",
            "CHROME_PUBLISHED",
            "CHROME_RESTORED",
        ]
        for entry in admin_api.db.audits:
            assert set(entry.changes) <= {"slot", "revision", "version"}
            assert entry.changes["slot"] == "header"
        assert admin_api.db.audits[-1].changes == {
            "slot": "header",
            "revision": 5,
            "version": 1,
        }
        assert admin_api.db.commits == 5
        assert any(
            "ON CONFLICT (key) DO NOTHING" in sql for sql in admin_api.db.statements
        )
        assert any("FOR UPDATE" in sql for sql in admin_api.db.statements)


async def test_version_cap_keeps_published_and_numbers_remain_monotonic(client):
    async with client:
        await save(client)
        state = None
        for revision in range(1, 23):
            response = await publish(client, revision)
            assert response.status_code == 200
            state = response.json()
        assert state["published_version"] == 22 and state["revision"] == 23
        assert [item["version"] for item in state["versions"]] == list(range(22, 2, -1))
        assert state["versions"][0]["layout"] == state["published"]
        response = await client.post(
            f"{ADMIN}/chrome/header/restore",
            json={"expected_revision": 23, "version": 3},
        )
        assert response.status_code == 200
        state = (await publish(client, 24)).json()
        assert state["published_version"] == 23
        assert len(state["versions"]) == 20


@pytest.mark.parametrize("failure", ["flush", "audit", "commit"])
@pytest.mark.parametrize("operation", ["publish", "unpublish"])
async def test_write_or_audit_failure_rolls_back_publication(
    client, admin_api, failure, operation
):
    async with client:
        await save(client)
        await publish(client, 1)
        await save(client, revision=2, data=layout("topbar"))
        before = deepcopy(admin_api.db.rows["chrome_builder:header"].value)
        admin_api.db.fail = failure
        response = await client.post(
            f"{ADMIN}/chrome/header/{operation}", json={"expected_revision": 3}
        )
        assert response.status_code == 500
        assert response.headers["cache-control"] == "private, no-store"
        assert admin_api.db.rows["chrome_builder:header"].value == before
        assert len(admin_api.db.audits) == 3
        assert admin_api.db.rollbacks == 1


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"version": 1, "slot": "header", "rows": []},
        {"version": 2, "slot": "header", "rows": []},
        default_layout("footer").model_dump(),
    ],
)
async def test_portal_invalid_stored_publication_falls_back_to_null(
    client, admin_api, bad
):
    admin_api.db.rows["chrome_builder:header"] = SimpleNamespace(
        key="chrome_builder:header",
        value={"published": bad, "draft": default_layout("header").model_dump()},
    )
    async with client:
        response = await client.get(PORTAL)
    assert response.status_code == 200
    assert response.json() == {"header": None, "footer": None}


@pytest.mark.parametrize("footer_builder", [None, {"enabled": True, "rows": []}])
async def test_settings_update_keeps_head_footer_builder_behavior(footer_builder):
    db = MemorySession()
    db.rows["site_appearance"] = SimpleNamespace(
        key="site_appearance", value={"footer_builder": {"enabled": True, "rows": []}}
    )
    payload = SiteSettingsPayload(phone="updated", footer_builder=footer_builder)
    updated = await SettingService().update_site_settings(db, payload)
    assert updated.phone == "updated"
    assert updated.footer_builder == payload.footer_builder
    assert db.rows["site_appearance"].value == payload.model_dump()


WRITES = [route for route in routes() if route[0] != "GET"]


@pytest.mark.parametrize("method,path,body", WRITES)
@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "https://admin.example.evil"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Origin": "https://admin.example", "Sec-Fetch-Site": "cross-site"},
    ],
)
async def test_origin_guard_on_every_write(
    client, admin_api, monkeypatch, method, path, body, headers
):
    monkeypatch.setattr(
        settings, "BACKEND_CORS_ORIGINS", ["https://admin.example", "*"]
    )
    monkeypatch.setattr(settings, "ENV", "production")
    async with client:
        response = await client.request(method, path, json=body, headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CHROME_ORIGIN_REJECTED"
    assert response.headers["cache-control"] == "private, no-store"
    assert not admin_api.db.statements


@pytest.mark.parametrize(
    "env,origin,expected",
    [
        ("production", None, 200),
        ("production", "https://admin.example", 200),
        ("production", "http://localhost:5173", 403),
        ("development", "http://localhost:5173", 200),
        ("development", "https://127.0.0.1:5173", 200),
        ("development", "http://localhost.evil:5173", 403),
        ("development", "http://localhost:5173/", 403),
        ("development", "https://elsewhere.example", 403),
        ("test", "http://localhost:5173", 403),
    ],
)
async def test_origin_guard_matches_app_cors(
    client, monkeypatch, env, origin, expected
):
    monkeypatch.setattr(settings, "BACKEND_CORS_ORIGINS", ["https://admin.example"])
    monkeypatch.setattr(settings, "ENV", env)
    async with client:
        response = await client.put(
            f"{ADMIN}/chrome/header/draft",
            json={
                "expected_revision": 0,
                "layout": default_layout("header").model_dump(),
            },
            headers={} if origin is None else {"Origin": origin},
        )
    assert response.status_code == expected


@pytest.mark.parametrize("method,path,body", WRITES)
@pytest.mark.parametrize(
    "content_type", [None, "text/plain", "application/x-www-form-urlencoded"]
)
async def test_every_write_requires_json(
    client, admin_api, method, path, body, content_type
):
    headers = {} if content_type is None else {"Content-Type": content_type}
    async with client:
        response = await client.request(
            method, path, content=json.dumps(body), headers=headers
        )
    assert response.status_code == 415
    assert not admin_api.db.statements


async def test_json_charset_is_allowed(client):
    async with client:
        response = await client.put(
            f"{ADMIN}/chrome/header/draft",
            content=json.dumps(
                {
                    "expected_revision": 0,
                    "layout": default_layout("header").model_dump(),
                }
            ),
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
    assert response.status_code == 200


@pytest.mark.parametrize(
    "method,suffix,body",
    [
        ("GET", "", None),
        ("PUT", "/draft", {"expected_revision": 0, "layout": layout()}),
        ("POST", "/publish", {"expected_revision": 0}),
        ("POST", "/restore", {"expected_revision": 0, "version": 1}),
        ("POST", "/unpublish", {"expected_revision": 0}),
    ],
)
async def test_invalid_slot_is_422(client, admin_api, method, suffix, body):
    async with client:
        response = await client.request(
            method, f"{ADMIN}/chrome/other{suffix}", json=body
        )
    assert response.status_code == 422
    assert response.headers["cache-control"] == "private, no-store"
    assert not admin_api.db.statements


async def test_slot_mismatch_cannot_be_saved(client, admin_api):
    async with client:
        response = await save(client, data=default_layout("footer").model_dump())
    assert response.status_code == 422
    assert not admin_api.db.rows and not admin_api.db.audits


async def test_slots_have_independent_revisions_and_publications(client):
    async with client:
        assert (await save(client)).json()["revision"] == 1
        assert (await save(client, slot="footer")).json()["revision"] == 1
        response = await publish(client, 1, slot="footer")
        assert response.status_code == 200
        assert response.json()["published_version"] == 1
        header = (await client.get(f"{ADMIN}/chrome/header")).json()
        assert header["revision"] == 1 and header["published"] is None
        assert (await client.get(PORTAL)).json() == {
            "header": None,
            "footer": default_layout("footer").model_dump(),
        }


@pytest.mark.parametrize(
    "suffix,body",
    [
        ("publish", {"expected_revision": True}),
        ("publish", {"expected_revision": "0"}),
        ("publish", {"expected_revision": -1}),
        ("publish", {"expected_revision": 0, "layout": {}}),
        ("restore", {"expected_revision": 0, "version": 0}),
        ("restore", {"expected_revision": 0, "version": 1, "extra": True}),
        ("unpublish", {"expected_revision": False}),
        ("unpublish", {"expected_revision": 0, "extra": True}),
    ],
)
async def test_write_requests_reject_invalid_revisions_and_unknown_fields(
    client, admin_api, suffix, body
):
    async with client:
        response = await client.post(f"{ADMIN}/chrome/header/{suffix}", json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert not admin_api.db.statements


@pytest.mark.parametrize("field", ["href", "links", "image_object_key"])
@pytest.mark.parametrize("url", ["/khoa/[abc]", "/khoa/abc]"])
def test_review_b1_rejects_brackets_in_every_url(field, url):
    data = layout()
    first_block(data)[field] = (
        url if field != "links" else [{"label_vi": "", "label_en": "", "href": url}]
    )
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize("field", ["href", "links", "image_object_key"])
@pytest.mark.parametrize(
    "url",
    [
        "https://",
        "https://exa mple.com",
        "https://a.com:99999",
        "http://a.com:not-a-port",
        "https://a.com:65536",
        "http ://x",
        "https://a.com/a b",
        "https://a.com/\u00a0b",
        "https://a.com/\ufeffb",
        " https://a.com",
    ],
)
def test_review_b2_rejects_malformed_http_and_whitespace(field, url):
    data = layout()
    first_block(data)[field] = (
        url if field != "links" else [{"label_vi": "", "label_en": "", "href": url}]
    )
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "HTTP://localhost:0/a",
        "http://a.com:65535/",
        "https://a.com/a%20b",
        "https://a.com/%5Babc%5D",
        "https://xn--bcher-kva.example/a",
    ],
)
def test_review_b2_accepts_parseable_http_urls(url):
    data = layout()
    first_block(data).update(
        href=url,
        image_object_key=url,
        links=[{"label_vi": "", "label_en": "", "href": url}],
    )
    ChromeLayout.model_validate(data)


@pytest.mark.parametrize(
    "link,field,limit,prefix",
    [
        (False, "title_vi", 255, ""),
        (False, "title_en", 255, ""),
        (False, "text_vi", 2000, ""),
        (False, "text_en", 2000, ""),
        (False, "href", 500, "/"),
        (False, "image_object_key", 512, ""),
        (False, "image_alt_vi", 255, ""),
        (False, "image_alt_en", 255, ""),
        (True, "label_vi", 150, ""),
        (True, "label_en", 150, ""),
        (True, "href", 500, "/"),
    ],
)
def test_review_b3_string_limits_use_utf16_units(link, field, limit, prefix):
    data = layout()
    block = first_block(data)
    block["links"] = [{"label_vi": "", "label_en": "", "href": ""}]
    target = block["links"][0] if link else block
    remaining = limit - len(prefix)
    target[field] = prefix + "\U0001f642" * (remaining // 2) + "a" * (remaining % 2)
    ChromeLayout.model_validate(data)
    target[field] += "\U0001f642"
    with pytest.raises(ValidationError):
        ChromeLayout.model_validate(data)


def stored_chrome_with_corruption(component):
    valid = default_layout("header").model_dump()
    state = {
        "revision": 7,
        "draft": deepcopy(valid),
        "published": deepcopy(valid),
        "published_version": 1,
        "updated_at": "2026-11-30T00:00:00+00:00",
        "updated_by": "old-admin",
        "versions": [
            {
                "version": 1,
                "published_at": "2026-11-30T00:00:00+00:00",
                "published_by": "old-admin",
                "layout": deepcopy(valid),
            }
        ],
    }
    invalid = {"version": 2, "slot": "header", "rows": []}
    if component == "versions":
        state["versions"] = [
            None,
            {
                **state["versions"][0],
                "version": 99,
                "layout": invalid,
            },
            *state["versions"],
        ]
    else:
        state[component] = invalid
    return state


@pytest.mark.parametrize("component", ["draft", "published", "versions"])
async def test_review_b4_admin_get_filters_corruption_without_changing_storage(
    client, admin_api, component
):
    stored = stored_chrome_with_corruption(component)
    admin_api.db.rows["chrome_builder:header"] = SimpleNamespace(
        key="chrome_builder:header", value=deepcopy(stored)
    )
    async with client:
        response = await client.get(f"{ADMIN}/chrome/header")
    assert response.status_code == 200
    state = response.json()
    assert state["revision"] == 7 and state["updated_by"] == "old-admin"
    assert [version["version"] for version in state["versions"]] == [1]
    if component != "versions":
        assert state[component] is None
    assert admin_api.db.rows["chrome_builder:header"].value == stored
    assert not admin_api.db.audits and admin_api.db.commits == 0


@pytest.mark.parametrize("component", ["draft", "published", "versions"])
@pytest.mark.parametrize("operation", ["draft", "publish", "restore", "unpublish"])
async def test_review_b4_corruption_does_not_block_unrelated_writes(
    client, admin_api, component, operation
):
    stored = stored_chrome_with_corruption(component)
    admin_api.db.rows["chrome_builder:header"] = SimpleNamespace(
        key="chrome_builder:header", value=deepcopy(stored)
    )
    body = {"expected_revision": 7}
    if operation == "draft":
        body["layout"] = default_layout("header").model_dump()
    elif operation == "restore":
        body["version"] = 1
    async with client:
        response = await client.request(
            "PUT" if operation == "draft" else "POST",
            f"{ADMIN}/chrome/header/{operation}",
            json=body,
        )
    if component == "draft" and operation == "publish":
        assert response.status_code == 422
        assert admin_api.db.rows["chrome_builder:header"].value == stored
        assert not admin_api.db.audits
        return
    assert response.status_code == 200
    assert response.json()["revision"] == 8
    if operation == "publish" and component == "versions":
        assert response.json()["published_version"] == 100
    if operation == "unpublish":
        value = admin_api.db.rows["chrome_builder:header"].value
        assert value["published"] is None and value["published_version"] is None
        assert value["draft"] == stored["draft"]
        assert value["versions"] == stored["versions"]
    elif operation != "publish":
        assert (
            admin_api.db.rows["chrome_builder:header"].value["published"]
            == (stored["published"])
        )


@pytest.mark.parametrize("slot", ["header", "footer"])
async def test_review_b5_unpublish_preserves_draft_history_and_version_counter(
    client, admin_api, slot
):
    appearance = {"footer_builder": {"enabled": True, "rows": []}}
    admin_api.db.rows["site_appearance"] = SimpleNamespace(
        key="site_appearance", value=deepcopy(appearance)
    )
    async with client:
        await save(client, slot=slot)
        published = (await publish(client, 1, slot=slot)).json()
        before = (
            await save(
                client,
                slot=slot,
                revision=2,
                data=layout("topbar" if slot == "header" else "columns"),
            )
        ).json()
        response = await client.post(
            f"{ADMIN}/chrome/{slot}/unpublish", json={"expected_revision": 3}
        )
        assert response.status_code == 200
        state = response.json()
        assert state["revision"] == 4
        assert state["published"] is None and state["published_version"] is None
        assert state["draft"] == before["draft"]
        assert state["versions"] == published["versions"]
        assert response.headers["cache-control"] == "private, no-store"
        assert (await client.get(PORTAL)).json()[slot] is None
        assert admin_api.db.rows["site_appearance"].value == appearance
        assert admin_api.db.audits[-1].action == "CHROME_UNPUBLISHED"
        assert admin_api.db.audits[-1].changes == {"slot": slot, "revision": 4}
        again = await client.post(
            f"{ADMIN}/chrome/{slot}/unpublish", json={"expected_revision": 4}
        )
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "CHROME_NOT_PUBLISHED"
        assert admin_api.db.rows[f"chrome_builder:{slot}"].value["revision"] == 4
        republished = await publish(client, 4, slot=slot)
        assert republished.status_code == 200
        assert republished.json()["published_version"] == 2


@pytest.mark.parametrize(
    "component,invalid",
    [
        (component, invalid)
        for component in ("draft", "published", "versions")
        for invalid in ("wrong_slot", "brackets", "empty")
        if component != "draft" or invalid != "empty"
    ],
)
async def test_review_b4_filters_layouts_invalid_under_current_publish_rules(
    client, admin_api, component, invalid
):
    stored = stored_chrome_with_corruption("draft")
    bad = default_layout("header").model_dump()
    if invalid == "wrong_slot":
        bad = default_layout("footer").model_dump()
    elif invalid == "brackets":
        first_block(bad)["href"] = "/khoa/[abc]"
    else:
        bad["rows"] = []
    stored["draft"] = default_layout("header").model_dump()
    if component == "versions":
        stored["versions"][0]["layout"] = bad
    else:
        stored[component] = bad
    admin_api.db.rows["chrome_builder:header"] = SimpleNamespace(
        key="chrome_builder:header", value=deepcopy(stored)
    )
    async with client:
        response = await client.get(f"{ADMIN}/chrome/header")
        portal = await client.get(PORTAL)
    assert response.status_code == 200
    assert response.json()[component] == ([] if component == "versions" else None)
    if component == "published":
        assert portal.json()["header"] is None
    assert admin_api.db.rows["chrome_builder:header"].value == stored


@pytest.mark.parametrize("missing_layout", [False, True])
async def test_review_b4_restore_invalid_version_is_422_and_keeps_publication(
    client, admin_api, missing_layout
):
    stored = stored_chrome_with_corruption("versions")
    if missing_layout:
        del stored["versions"][1]["layout"]
    admin_api.db.rows["chrome_builder:header"] = SimpleNamespace(
        key="chrome_builder:header", value=deepcopy(stored)
    )
    async with client:
        response = await client.post(
            f"{ADMIN}/chrome/header/restore",
            json={"expected_revision": 7, "version": 99},
        )
    assert response.status_code == 422
    assert admin_api.db.rows["chrome_builder:header"].value == stored
    assert not admin_api.db.audits and admin_api.db.commits == 0


async def test_review_b4_bad_version_metadata_does_not_block_get_or_publish(
    client, admin_api
):
    stored = stored_chrome_with_corruption("versions")
    stored["versions"] = [
        None,
        {},
        {"version": "100"},
        {"version": True},
        {**stored["versions"][-1], "version": 101, "published_at": None},
        stored["versions"][-1],
    ]
    admin_api.db.rows["chrome_builder:header"] = SimpleNamespace(
        key="chrome_builder:header", value=deepcopy(stored)
    )
    async with client:
        response = await client.get(f"{ADMIN}/chrome/header")
        assert response.status_code == 200
        assert [v["version"] for v in response.json()["versions"]] == [1]
        response = await publish(client, 7)
    assert response.status_code == 200
    assert response.json()["published_version"] == 102


async def test_review_b5_unpublish_without_publication_does_not_create_state(
    client, admin_api
):
    async with client:
        response = await client.post(
            f"{ADMIN}/chrome/header/unpublish", json={"expected_revision": 0}
        )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CHROME_NOT_PUBLISHED"
    assert not admin_api.db.rows and not admin_api.db.audits


async def test_review_b5_unpublish_keeps_capped_history_and_monotonic_versions(
    client, admin_api
):
    stored = stored_chrome_with_corruption("versions")
    valid = stored["versions"][-1]
    stored["versions"] = [{**valid, "version": v} for v in range(100, 80, -1)]
    stored["published_version"] = 100
    admin_api.db.rows["chrome_builder:header"] = SimpleNamespace(
        key="chrome_builder:header", value=deepcopy(stored)
    )
    async with client:
        response = await client.post(
            f"{ADMIN}/chrome/header/unpublish", json={"expected_revision": 7}
        )
        assert response.status_code == 200
        assert response.json()["versions"] == stored["versions"]
        response = await publish(client, 8)
    assert response.status_code == 200
    state = response.json()
    assert state["published_version"] == 101
    assert [v["version"] for v in state["versions"]] == list(range(101, 81, -1))
