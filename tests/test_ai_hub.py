"""Kết nối AI, phân công theo việc, quyền và thống kê (dùng database, AI giả)."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.modules.ai_hub.models import (
    AIConnection,
    AIModelPrice,
    AIRequestLog,
    AITaskSetting,
)
from app.modules.audit.models import AuditLog
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import User
from app.modules.auth.schemas import UserResponse
from app.modules.translation.exceptions import TranslationFailedException
from app.modules.translation.service import TranslationService
from app.shared.ai import client as ai_client
from app.shared.ai import url_guard
from app.shared.ai.errors import AICallError
from app.shared.ai.service import AIService

BASE = "/api/v1/ai-hub"
KEY = "sk-live-abcdefghijklmnop-4321"


@pytest.fixture(autouse=True)
def mock_ai_service():
    """Thay fixture chung: ở đây AIService chạy thật, chỉ mạng là giả."""
    yield


@pytest.fixture(autouse=True)
async def clean_tables(monkeypatch):
    monkeypatch.setattr(settings, "AI_CREDENTIALS_KEY", Fernet.generate_key().decode())

    async def wipe():
        async with SessionLocal() as db:
            for model in (AIRequestLog, AITaskSetting, AIModelPrice, AIConnection):
                await db.execute(delete(model))
            await db.execute(delete(AuditLog).where(AuditLog.target_type == "ai"))
            await db.commit()

    await wipe()
    yield
    await wipe()


@pytest.fixture
async def user_id():
    async with SessionLocal() as db:
        user = User(
            id=uuid.uuid4(),
            username=f"ai_{uuid.uuid4().hex[:8]}",
            email=f"{uuid.uuid4().hex[:8]}@example.test",
            password_hash="x",
            full_name="Người Dịch",
            is_active=True,
            role="super_admin",
            is_admin=True,
        )
        db.add(user)
        await db.commit()
        uid = user.id
    yield uid
    async with SessionLocal() as db:
        await db.execute(delete(AuditLog).where(AuditLog.actor_id == uid))
        await db.execute(delete(User).where(User.id == uid))
        await db.commit()


@pytest.fixture
def login(user_id):
    def set_role(role):
        async def current():
            return UserResponse(
                id=user_id,
                username="ai_tester",
                email="ai@example.test",
                full_name="Người Dịch",
                role=role,
                roles=[role],
                is_active=True,
                is_admin=role in ("super_admin", "admin"),
            )

        app.dependency_overrides[get_current_user] = current

    yield set_role
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def provider(monkeypatch):
    """Nhà cung cấp giả; ghi lại mọi yêu cầu nhận được."""

    class Provider:
        def __init__(self):
            self.requests = []
            self.reply = "Hello"
            self.status = 200
            self.finish = "stop"
            self.model = None

        def handle(self, request):
            body = json.loads(request.content) if request.content else {}
            self.requests.append(
                {
                    "host": request.headers["host"],
                    "path": request.url.path,
                    "auth": request.headers.get("authorization"),
                    "body": body,
                }
            )
            if request.url.path.endswith("/models"):
                return httpx.Response(200, json={"data": [{"id": "model-x"}]})
            if self.status != 200:
                return httpx.Response(
                    self.status, json={"error": {"message": f"bad key {KEY}"}}
                )
            return httpx.Response(
                200,
                json={
                    "model": self.model or body["model"],
                    "choices": [
                        {
                            "message": {"content": self.reply},
                            "finish_reason": self.finish,
                        }
                    ],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
                },
            )

    fake = Provider()

    async def resolve(host, port):
        return ["10.0.0.1"] if "internal" in host else ["93.184.216.34"]

    monkeypatch.setattr(url_guard, "_resolve", resolve)
    monkeypatch.setattr(
        ai_client, "_transport", lambda: httpx.MockTransport(fake.handle)
    )
    return fake


async def create(client, **overrides):
    payload = {"name": "OpenAI chính", "provider": "openai", "api_key": KEY}
    response = await client.post(f"{BASE}/connections", json={**payload, **overrides})
    assert response.status_code == 201, response.text
    return response.json()


async def all_logs():
    async with SessionLocal() as db:
        rows = await db.execute(select(AIRequestLog).order_by(AIRequestLog.created_at))
        return list(rows.scalars())


# --- Quyền ----------------------------------------------------------------

CID = uuid.UUID(int=1)
CONFIG_ROUTES = [
    ("GET", "/config", None),
    ("POST", "/connections", {"name": "x", "provider": "openai", "api_key": KEY}),
    ("POST", "/connections/models", {"provider": "openai", "api_key": KEY}),
    ("PATCH", f"/connections/{CID}", {"name": "y"}),
    ("DELETE", f"/connections/{CID}", None),
    ("POST", "/connections/test", {"provider": "openai", "api_key": KEY, "model": "m"}),
    ("POST", f"/connections/{CID}/test", {"model": "m"}),
    ("GET", f"/connections/{CID}/models", None),
    ("PUT", "/tasks/chatbot", {"connection_id": None, "model": "m"}),
    ("POST", "/tasks/chatbot/test", {"connection_id": None, "model": "m"}),
    ("DELETE", "/tasks/chatbot", None),
    ("GET", "/prices", None),
    ("PUT", "/prices", {"price_scope": "env", "model": "m"}),
]


@pytest.mark.parametrize("role", ["admin", "faculty_admin", "collaborator"])
@pytest.mark.parametrize("method,path,body", CONFIG_ROUTES)
async def test_only_super_admin_reaches_configuration(
    client, login, provider, role, method, path, body
):
    login(role)
    response = await client.request(method, BASE + path, json=body)
    assert response.status_code == 403
    assert provider.requests == []


@pytest.mark.parametrize("method,path,body", CONFIG_ROUTES)
async def test_guests_are_rejected(client, method, path, body):
    response = await client.request(method, BASE + path, json=body)
    assert response.status_code == 401


@pytest.mark.parametrize("path", ["/logs", "/spend", "/models"])
async def test_admin_keeps_read_access(client, login, provider, path):
    login("admin")
    assert (await client.get(BASE + path)).status_code == 200
    login("collaborator")
    assert (await client.get(BASE + path)).status_code == 403


async def test_old_settings_routes_are_gone(client, login):
    login("super_admin")
    for path in ("/api/v1/ai-hub/settings", "/api/v1/translation/ai/settings"):
        response = await client.post(path, json={"active_model": "m"})
        assert response.status_code in (404, 405)


async def test_admin_sees_connection_names_only(client, login, provider):
    login("super_admin")
    await create(client)
    login("admin")
    body = (await client.get(f"{BASE}/models")).json()
    assert [c["name"] for c in body["connections"]] == ["Cổng mặc định", "OpenAI chính"]
    assert set(body["connections"][1]) == {"id", "name", "models"}


# --- Kết nối --------------------------------------------------------------


async def test_key_is_encrypted_and_never_returned(client, login, provider):
    login("super_admin")
    created = await create(client)
    assert created["api_key_last4"] == "4321"
    assert created["has_key"] is True
    assert created["base_url"] == "https://api.openai.com/v1"
    config = await client.get(f"{BASE}/config")
    assert KEY not in config.text and "encrypted" not in config.text
    async with SessionLocal() as db:
        row = await db.get(AIConnection, uuid.UUID(created["id"]))
        assert KEY not in row.api_key_encrypted
        audit = (
            await db.execute(select(AuditLog).where(AuditLog.target_type == "ai"))
        ).scalars()
        assert KEY not in json.dumps([a.changes for a in audit])


async def test_several_keys_for_one_provider(client, login, provider):
    login("super_admin")
    await create(client, name="A")
    await create(client, name="B", api_key="sk-live-second-key-0000-9999")
    names = [
        c["name"] for c in (await client.get(f"{BASE}/config")).json()["connections"]
    ]
    assert names == ["A", "B"]
    duplicate = await client.post(
        f"{BASE}/connections", json={"name": "A", "provider": "openai", "api_key": KEY}
    )
    assert duplicate.status_code == 409


async def test_preset_address_cannot_be_overridden(client, login, provider):
    login("super_admin")
    created = await create(client, base_url="https://evil.example.com/v1")
    assert created["base_url"] == "https://api.openai.com/v1"


@pytest.mark.parametrize(
    "url", ["https://internal.example.com/v1", "http://omniroute:4000", None]
)
async def test_custom_connection_rejects_internal_addresses(
    client, login, provider, url
):
    login("super_admin")
    response = await client.post(
        f"{BASE}/connections",
        json={"name": "X", "provider": "custom", "base_url": url, "api_key": KEY},
    )
    assert response.status_code == 400
    assert KEY not in response.text


async def test_changing_address_requires_a_new_key(client, login, provider):
    login("super_admin")
    created = await create(
        client, provider="custom", base_url="https://one.example.com/v1"
    )
    path = f"{BASE}/connections/{created['id']}"
    moved = {"base_url": "https://two.example.com/v1"}
    assert (await client.patch(path, json=moved)).status_code == 400
    assert (await client.patch(path, json={"provider": "openai"})).status_code == 400
    ok = await client.patch(path, json={**moved, "api_key": "sk-new-key-000000-1111"})
    assert ok.status_code == 200
    assert ok.json()["api_key_last4"] == "1111"
    renamed = await client.patch(path, json={"name": "Tên mới"})
    assert renamed.json()["has_key"] is True


async def test_saving_without_encryption_key_is_refused(
    client, login, provider, monkeypatch
):
    login("super_admin")
    monkeypatch.setattr(settings, "AI_CREDENTIALS_KEY", "")
    response = await client.post(
        f"{BASE}/connections", json={"name": "A", "provider": "openai", "api_key": KEY}
    )
    assert response.status_code == 503
    assert "AI_CREDENTIALS_KEY" in response.json()["error"]["message"]
    config = (await client.get(f"{BASE}/config")).json()
    assert config["can_store_keys"] is False


async def test_validation_errors_do_not_echo_the_key(client, login, provider):
    login("super_admin")
    response = await client.post(
        f"{BASE}/connections",
        json={"name": "A", "provider": "openai", "api_key": f"{KEY} \n"},
    )
    assert response.status_code == 201  # khoảng trắng hai đầu được bỏ
    response = await client.post(
        f"{BASE}/connections",
        json={"name": "B", "provider": "openai", "api_key": f"{KEY} khóa"},
    )
    assert response.status_code == 422
    assert KEY not in response.text


async def test_connection_in_use_cannot_be_deleted_or_disabled(client, login, provider):
    login("super_admin")
    created = await create(client)
    path = f"{BASE}/connections/{created['id']}"
    task = {"connection_id": created["id"], "model": "m"}
    assert (await client.put(f"{BASE}/tasks/chatbot", json=task)).status_code == 200
    for response in (
        await client.delete(path),
        await client.patch(path, json={"is_enabled": False}),
    ):
        assert response.status_code == 409
        assert "Chatbot" in response.json()["error"]["message"]
    assert (await client.delete(f"{BASE}/tasks/chatbot")).status_code == 200
    assert (await client.delete(path)).status_code == 204


async def test_disabled_connection_cannot_be_assigned(client, login, provider):
    login("super_admin")
    created = await create(client, is_enabled=False)
    response = await client.put(
        f"{BASE}/tasks/chatbot", json={"connection_id": created["id"], "model": "m"}
    )
    assert response.status_code == 409


async def test_connection_test_reports_and_logs_result(client, login, provider):
    login("super_admin")
    created = await create(client)
    path = f"{BASE}/connections/{created['id']}/test"
    good = (await client.post(path, json={"model": "model-x"})).json()
    assert good["ok"] is True
    provider.status = 401
    bad = await client.post(path, json={"model": "model-x"})
    assert bad.status_code == 200
    assert bad.json()["ok"] is False
    assert "Khóa API" in bad.json()["message"]
    logs = await all_logs()
    assert [(log.task, log.status) for log in logs] == [
        ("connection_test", "SUCCESS"),
        ("connection_test", "FAILED"),
    ]
    assert KEY not in logs[1].error_message
    config = (await client.get(f"{BASE}/config")).json()
    assert config["connections"][0]["last_test_ok"] is False


async def test_task_test_updates_connection_status(client, login, provider):
    login("super_admin")
    created = await create(client)
    provider.status = 429
    await client.post(
        f"{BASE}/connections/{created['id']}/test", json={"model": "model-x"}
    )
    provider.status = 200
    result = await client.post(
        f"{BASE}/tasks/chatbot/test",
        json={"connection_id": created["id"], "model": "model-x"},
    )
    assert result.json()["ok"] is True
    connection = (await client.get(f"{BASE}/config")).json()["connections"][0]
    assert connection["last_test_ok"] is True


async def test_testing_a_connection_keeps_the_task_failure_warning(
    client, login, provider
):
    login("super_admin")
    created = await create(client)
    await client.put(
        f"{BASE}/tasks/chatbot",
        json={"connection_id": created["id"], "model": "model-x"},
    )
    provider.status = 429
    with pytest.raises(AICallError):
        await AIService().generate_text("Xin chào", task="chatbot")
    await client.post(
        f"{BASE}/connections/{created['id']}/test", json={"model": "model-x"}
    )
    tasks = (await client.get(f"{BASE}/config")).json()["tasks"]
    chatbot = next(task for task in tasks if task["task"] == "chatbot")
    assert chatbot["last_call_ok"] is False


async def test_unsaved_connection_can_be_tested(client, login, provider):
    login("super_admin")
    body = {"provider": "groq", "api_key": KEY, "model": "m"}
    response = await client.post(f"{BASE}/connections/test", json=body)
    assert response.json()["ok"] is True
    assert provider.requests[0]["host"] == "api.groq.com"
    blocked = await client.post(
        f"{BASE}/connections/test",
        json={
            "provider": "custom",
            "base_url": "https://internal.example.com/v1",
            "api_key": KEY,
            "model": "m",
        },
    )
    assert blocked.json()["ok"] is False
    assert len(provider.requests) == 1


async def test_model_list(client, login, provider):
    login("super_admin")
    created = await create(client)
    response = await client.get(f"{BASE}/connections/{created['id']}/models")
    assert response.json() == {"models": ["model-x"]}


# --- Phân công ------------------------------------------------------------


async def test_unconfigured_tasks_use_env(provider, monkeypatch):
    monkeypatch.setattr(settings, "CHATBOT_MODEL", "env-chat")
    monkeypatch.setattr(settings, "AI_DEFAULT_MODEL", "env-default")
    monkeypatch.setattr(settings, "AI_BASE_URL", "http://gateway:4000/")
    monkeypatch.setattr(settings, "AI_API_KEY", "gateway-key")
    ai = AIService()
    await ai.generate_text("hi", task="chatbot", temperature=0.1, max_tokens=500)
    await ai.generate_text("hi", task="translation", temperature=0.0)
    chat, translate = provider.requests
    assert chat["path"] == "/v1/chat/completions"
    assert chat["auth"] == "Bearer gateway-key"
    assert chat["body"]["model"] == "env-chat"
    assert (chat["body"]["temperature"], chat["body"]["max_tokens"]) == (0.1, 500)
    assert translate["body"]["model"] == "env-default"
    assert translate["body"]["temperature"] == 0.0


async def test_each_task_uses_its_own_connection_and_model(client, login, provider):
    login("super_admin")
    openai = await create(client)
    groq = await create(
        client, name="Groq", provider="groq", api_key="gsk-groq-key-000-7777"
    )
    await client.put(
        f"{BASE}/tasks/chatbot",
        json={
            "connection_id": openai["id"],
            "model": "chat-m",
            "temperature": None,
            "max_output_tokens": 900,
        },
    )
    await client.put(
        f"{BASE}/tasks/translation",
        json={"connection_id": groq["id"], "model": "trans-m", "temperature": 0.3},
    )
    ai = AIService()
    await ai.generate_text("hi", task="chatbot", temperature=0.1, max_tokens=500)
    await ai.generate_text("hi", task="translation", temperature=0.0)
    await ai.generate_text("hi", task="seo", temperature=0.2, max_tokens=800)
    chat, translate, seo = provider.requests
    assert (chat["host"], chat["auth"]) == ("api.openai.com", f"Bearer {KEY}")
    assert chat["body"]["model"] == "chat-m"
    assert chat["body"]["max_completion_tokens"] == 900
    assert "temperature" not in chat["body"]
    assert translate["host"] == seo["host"] == "api.groq.com"
    assert translate["body"]["temperature"] == 0.3
    assert seo["body"]["model"] == "trans-m"
    assert seo["body"]["temperature"] == 0.2
    logs = await all_logs()
    assert [log.task for log in logs] == ["chatbot", "translation", "seo"]
    assert [log.connection_name for log in logs] == ["OpenAI chính", "Groq", "Groq"]


async def test_lost_encryption_key_never_falls_back(
    client, login, provider, monkeypatch
):
    login("super_admin")
    created = await create(client)
    await client.put(
        f"{BASE}/tasks/chatbot", json={"connection_id": created["id"], "model": "m"}
    )
    monkeypatch.setattr(settings, "AI_CREDENTIALS_KEY", Fernet.generate_key().decode())
    with pytest.raises(ai_client.AICallError) as exc:
        await AIService().generate_text("hi", task="chatbot")
    assert exc.value.kind == "credentials"
    assert provider.requests == []
    config = (await client.get(f"{BASE}/config")).json()
    assert config["connections"][0]["needs_new_key"] is True
    chatbot = next(t for t in config["tasks"] if t["task"] == "chatbot")
    assert chatbot["last_call_ok"] is False


async def test_empty_answer_is_an_error_but_usage_is_kept(provider):
    provider.reply = ""
    provider.finish = "length"
    with pytest.raises(ai_client.AICallError):
        await AIService().generate_text("hi", task="chatbot")
    log = (await all_logs())[0]
    assert (log.status, log.tokens_prompt, log.tokens_completion) == (
        "FAILED",
        1000,
        500,
    )


# --- Dịch -----------------------------------------------------------------


@pytest.fixture
def translator(monkeypatch):
    service = TranslationService()
    cache = {}

    async def get(text, lang, context=None, scope=""):
        return cache.get((text, lang, context, scope))

    async def put(text, lang, value, context=None, scope=""):
        cache[(text, lang, context, scope)] = value

    monkeypatch.setattr(service, "_get_cache", get)
    monkeypatch.setattr(service, "_set_cache", put)
    service.test_cache = cache
    return service


async def test_translation_records_the_editor(translator, provider, user_id):
    actor = {"user_id": user_id, "username": "bien_tap"}
    result = await translator.translate_text("Xin chào", ["en"], actor=actor)
    assert result["en"] == "Hello"
    log = (await all_logs())[0]
    assert (log.task, log.user_id, log.username) == ("translation", user_id, "bien_tap")


async def test_translation_failure_is_reported(translator, provider):
    provider.status = 500
    with pytest.raises(TranslationFailedException) as exc:
        await translator.translate_text("Xin chào", ["en"])
    assert exc.value.status_code == 502
    with pytest.raises(TranslationFailedException):
        await translator.translate_html("<p>Xin chào</p>", ["en"])
    calls = len(provider.requests)
    with pytest.raises(TranslationFailedException):
        await translator.translate_batch(["Một câu", "Hai câu"], ["en"])
    assert len(provider.requests) == calls + 1  # không gọi lại từng câu khi AI sập
    assert translator.test_cache == {}


async def test_truncated_translation_is_not_cached(translator, provider):
    provider.finish = "length"
    with pytest.raises(TranslationFailedException):
        await translator.translate_html("<p>Xin chào</p>", ["en"])
    assert translator.test_cache == {}


async def test_changing_model_does_not_reuse_old_translations(
    translator, provider, client, login
):
    login("super_admin")
    await translator.translate_text("Xin chào", ["en"])
    await translator.translate_text("Xin chào", ["en"])
    assert len(provider.requests) == 1
    await client.put(
        f"{BASE}/tasks/translation", json={"connection_id": None, "model": "mới"}
    )
    await translator.translate_text("Xin chào", ["en"])
    assert provider.requests[-1]["body"]["model"] == "mới"


async def test_malformed_batch_falls_back_to_single_calls(translator, provider):
    provider.reply = "Hello"  # không phải JSON array
    result = await translator.translate_batch(["Một câu", "Hai câu"], ["en"])
    assert [item["en"] for item in result] == ["Hello", "Hello"]
    assert len(provider.requests) == 3


# --- Chi phí và thống kê ---------------------------------------------------


async def test_cost_uses_price_table_and_flags_unknown_prices(client, login, provider):
    login("super_admin")
    created = await create(client)
    await client.put(
        f"{BASE}/tasks/chatbot", json={"connection_id": created["id"], "model": "m"}
    )
    provider.model = "m-2026"
    await AIService().generate_text("hi", task="chatbot")
    prices = (await client.get(f"{BASE}/prices")).json()
    missing = {(p["price_scope"], p["model"]) for p in prices if not p["has_price"]}
    assert ("openai", "m-2026") in missing
    price = {"price_scope": "openai", "input_per_1m": 2, "output_per_1m": 8}
    await client.put(f"{BASE}/prices", json={**price, "model": "m"})
    await AIService().generate_text("hi", task="chatbot")
    await client.put(
        f"{BASE}/prices", json={**price, "model": "m-2026", "input_per_1m": 4}
    )
    await AIService().generate_text("hi", task="chatbot")
    logs = await all_logs()
    assert [log.cost_source for log in logs] == ["none", "price_table", "price_table"]
    assert [log.cost for log in logs] == pytest.approx([0, 0.006, 0.008])
    spend = (await client.get(f"{BASE}/spend")).json()
    assert spend["totals"]["unpriced_requests"] == 1
    assert spend["totals"]["total_cost"] == pytest.approx(0.014)


async def add_log(created_at, **overrides):
    values = {
        "model": "m",
        "prompt": "p",
        "tokens_prompt": 10,
        "tokens_completion": 5,
        "cost": 1.0,
        "latency_ms": 1,
        "status": "SUCCESS",
        "created_at": created_at,
        **overrides,
    }
    async with SessionLocal() as db:
        db.add(AIRequestLog(**values))
        await db.commit()


async def test_daily_chart_covers_the_latest_30_days(client, login):
    login("admin")
    now = datetime.now(UTC)
    for days in range(0, 60, 2):
        await add_log(now - timedelta(days=days))
    body = (await client.get(f"{BASE}/spend", params={"period": "day"})).json()
    today = (now + timedelta(hours=7)).date()
    labels = [item["label"] for item in body["time_series"]]
    expected = [today - timedelta(days=d) for d in range(29, -1, -1)]
    assert labels == [day.isoformat() for day in expected]
    assert body["time_series"][-1]["total_requests"] == 1
    assert body["time_series"][-2]["total_requests"] == 0
    assert body["totals"]["total_requests"] == 15


async def test_month_and_year_ranges(client, login):
    login("admin")
    today = (datetime.now(UTC) + timedelta(hours=7)).date()
    for period, count in (("month", 12), ("year", 5)):
        body = (await client.get(f"{BASE}/spend", params={"period": period})).json()
        labels = [item["label"] for item in body["time_series"]]
        assert len(labels) == count
        assert labels == sorted(set(labels))
        assert today.isoformat().startswith(labels[-1])


async def test_all_breakdowns_match_the_log(client, login, user_id):
    login("admin")
    now = datetime.now(UTC)
    await add_log(now, task="chatbot", cost=1.5)
    await add_log(now, task="translation", cost=2.5, user_id=user_id, username="old")
    await add_log(now, task="translation", cost=1.0, user_id=user_id, username="new")
    await add_log(now, task=None, cost=4.0, cost_source="legacy")
    await add_log(now, task="chatbot", cost=0, status="FAILED")
    await add_log(now - timedelta(days=400), cost=100)
    for period, cost, count in (("day", 9, 5), ("month", 9, 5), ("all", 109, 6)):
        body = (await client.get(f"{BASE}/spend", params={"period": period})).json()
        for part in ("time_series", "user_spend", "task_spend", "model_spend"):
            assert sum(i["total_cost"] for i in body[part]) == pytest.approx(cost)
            assert sum(i["total_requests"] for i in body[part]) == count
        assert body["totals"]["total_cost"] == pytest.approx(cost)
        assert body["totals"]["failed_requests"] == 1
        assert body["totals"]["legacy_requests"] == 1
    assert len([u for u in body["user_spend"] if u["user_id"]]) == 1
    logs = (await client.get(f"{BASE}/logs", params={"page_size": 100})).json()
    assert logs["total"] == 6


async def test_days_follow_vietnam_time(client, login):
    login("admin")
    vn_today = (datetime.now(UTC) + timedelta(hours=7)).date()
    midnight = datetime(vn_today.year, vn_today.month, vn_today.day, tzinfo=UTC)
    midnight -= timedelta(hours=7)
    await add_log(midnight)
    await add_log(midnight - timedelta(seconds=1))
    series = (await client.get(f"{BASE}/spend")).json()["time_series"]
    assert [item["total_requests"] for item in series[-2:]] == [1, 1]
    assert series[-1]["label"] == vn_today.isoformat()


async def test_log_filters(client, login, user_id):
    login("admin")
    now = datetime.now(UTC)
    await add_log(now, task="chatbot", model="real-model")
    await add_log(now, task="translation", user_id=user_id, username="u")

    async def total(**params):
        response = await client.get(f"{BASE}/logs", params=params)
        assert response.status_code == 200, response.text
        return response.json()["total"]

    assert await total(system_only=True) == 1
    assert await total(user_id=str(user_id)) == 1
    assert await total(task="chatbot") == 1
    assert await total(model="real-model") == 1
    models = (await client.get(f"{BASE}/models")).json()["log_models"]
    assert models == ["m", "real-model"]


async def test_playground_uses_selected_connection(client, login, provider):
    login("super_admin")
    created = await create(client)
    login("admin")
    response = await client.post(
        f"{BASE}/playground",
        json={"connection_id": created["id"], "model": "play", "prompt": "hi"},
    )
    assert response.json()["response"] == "Hello"
    assert provider.requests[0]["host"] == "api.openai.com"
    provider.status = 401
    failed = await client.post(
        f"{BASE}/playground",
        json={"connection_id": created["id"], "model": "play", "prompt": "hi"},
    )
    assert failed.status_code == 502
    assert KEY not in failed.text
    assert [log.task for log in await all_logs()] == ["playground", "playground"]


async def test_embedding_sandbox_still_uses_the_gateway(client, login, monkeypatch):
    def handle(request):
        assert request.url.path == "/v1/embeddings"
        return httpx.Response(
            200,
            json={
                "data": [{"embedding": [0.5] * 3072}],
                "model": "emb",
                "usage": {"prompt_tokens": 3},
            },
        )

    monkeypatch.setattr(ai_client, "_transport", lambda: httpx.MockTransport(handle))
    login("admin")
    response = await client.post(
        f"{BASE}/embedding-playground", json={"model": "emb", "input": "x"}
    )
    assert response.json()["dimensions"] == 1536
    body = (await client.get(f"{BASE}/logs", params={"model_type": "embedding"})).json()
    assert body["total"] == 1
