"""Cả trường có thể chung một IP: người này gõ sai không được khoá người khác."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.core.security import create_access_token
from app.main import app
from app.modules.auth.schemas import MIN_PASSWORD_LENGTH
from app.modules.chatbot.routers import get_chatbot_service

LOGIN = "/api/v1/auth/login"


@pytest.mark.asyncio
async def test_failed_logins_lock_only_that_account(client, admin_credentials):
    username, password = admin_credentials
    victim = f"nobody-{uuid.uuid4().hex[:8]}"
    bad = [
        (await client.post(LOGIN, json={"username": victim, "password": "wrong"})).status_code
        for _ in range(6)
    ]
    assert bad == [401] * 5 + [429]

    # Đồng nghiệp cùng IP vẫn đăng nhập được, và việc đó không mở khoá tài khoản đang bị thử.
    ok = await client.post(LOGIN, json={"username": username, "password": password})
    assert ok.status_code == 200
    client.cookies.clear()
    again = await client.post(LOGIN, json={"username": victim, "password": "wrong"})
    assert again.status_code == 429


@pytest.mark.asyncio
@pytest.mark.parametrize("with_token", [False, True])
async def test_login_has_a_ceiling_per_ip(client, monkeypatch, with_token):
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN", "7/minute")
    codes = [
        (
            await client.post(
                LOGIN,
                json={"username": f"spray-{i}", "password": "wrong"},
                # Mỗi lần một phiên đăng nhập khác nhau cũng không được mở bộ đếm mới.
                headers={"Authorization": f"Bearer {create_access_token(subject=str(uuid.uuid4()))}"}
                if with_token
                else {},
            )
        ).status_code
        for i in range(8)
    ]
    assert codes == [401] * 7 + [429]


@pytest.mark.asyncio
async def test_chatbot_counts_each_session_with_a_ceiling_per_ip(client, monkeypatch):
    monkeypatch.setattr(settings, "CHATBOT_RATE_LIMIT_PER_MIN", 2)
    monkeypatch.setattr(settings, "CHATBOT_IP_RATE_LIMIT_PER_MIN", 4)
    reply = SimpleNamespace(answer="ok", kind="faq", sources=[])
    app.dependency_overrides[get_chatbot_service] = lambda: SimpleNamespace(
        answer=AsyncMock(return_value=reply)
    )

    async def ask(session: str) -> int:
        res = await client.post(
            "/api/v1/portal/chatbot/messages",
            json={"session_id": session, "message": "xin chào"},
        )
        return res.status_code

    first, second, third = (uuid.uuid4().hex for _ in range(3))
    try:
        # Người gửi quá nhanh chỉ bị chặn riêng, không ăn vào phần của người khác.
        assert [await ask(first) for _ in range(6)] == [200, 200, 429, 429, 429, 429]
        assert [await ask(second) for _ in range(2)] == [200, 200]
        # Đổi session liên tục vẫn dừng ở trần của IP.
        assert await ask(third) == 429
    finally:
        app.dependency_overrides.pop(get_chatbot_service, None)


@pytest.mark.asyncio
async def test_new_passwords_need_ten_characters(client, admin_headers, admin_credentials):
    _, password = admin_credentials
    assert len(password) < MIN_PASSWORD_LENGTH  # mật khẩu ngắn đặt từ trước vẫn đăng nhập được

    short, long = "a" * (MIN_PASSWORD_LENGTH - 1), "a" * MIN_PASSWORD_LENGTH
    changed = await client.put(
        "/api/v1/admin/profile/password",
        headers=admin_headers,
        json={"current_password": password, "new_password": short},
    )
    assert changed.status_code == 422
    # Đủ dài thì qua được bước kiểm tra độ dài (sai mật khẩu hiện tại nên chưa đổi gì).
    changed = await client.put(
        "/api/v1/admin/profile/password",
        headers=admin_headers,
        json={"current_password": "wrong", "new_password": long},
    )
    assert changed.status_code in (400, 401, 403)

    name = f"pw-{uuid.uuid4().hex[:8]}"
    created = await client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={"username": name, "email": f"{name}@test.com", "full_name": "PW", "password": short},
    )
    assert created.status_code == 422
