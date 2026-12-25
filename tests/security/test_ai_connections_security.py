"""Mã hóa khóa AI, chống SSRF và cách gọi nhà cung cấp (không cần mạng hay database)."""

import json

import httpx
import pytest
from cryptography.fernet import Fernet

from app.core.config import settings
from app.shared.ai import client as ai_client
from app.shared.ai import credentials, url_guard
from app.shared.ai.errors import AICallError
from app.shared.ai.presets import PRESETS
from app.shared.ai.types import AITarget

SECRET = "sk-test-abcdefghijklmnop-9876"


@pytest.fixture
def credentials_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "AI_CREDENTIALS_KEY", key)
    return key


def target(**overrides) -> AITarget:
    values = {
        "connection_id": None,
        "connection_name": "Test",
        "provider": "custom",
        "price_scope": "custom:x",
        "api_style": "openai",
        "base_url": "https://llm.example.com/v1",
        "token_param": "max_tokens",
        "api_key": SECRET,
        "model": "model-a",
        "trusted": False,
    }
    return AITarget(**{**values, **overrides})


def use_transport(monkeypatch, handler, addresses=("93.184.216.34",)):
    """Thay mạng thật bằng handler, giữ nguyên bước kiểm tra địa chỉ."""

    async def resolve(host, port):
        return list(addresses)

    monkeypatch.setattr(url_guard, "_resolve", resolve)
    monkeypatch.setattr(
        ai_client, "_transport", lambda: httpx.MockTransport(handler)
    )


# --- Mã hóa ---------------------------------------------------------------


def test_key_survives_secret_key_change(credentials_key, monkeypatch):
    token = credentials.encrypt_api_key(SECRET)
    assert SECRET not in token
    monkeypatch.setattr(settings, "SECRET_KEY", "another-secret-key-0123456789-abcdef")
    assert credentials.decrypt_api_key(token) == SECRET


def test_encryption_key_can_be_rotated(credentials_key, monkeypatch):
    token = credentials.encrypt_api_key(SECRET)
    new_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "AI_CREDENTIALS_KEY", f"{new_key},{credentials_key}")
    assert credentials.decrypt_api_key(token) == SECRET


@pytest.mark.parametrize("value", ["", "not-a-fernet-key"])
def test_missing_or_invalid_encryption_key_is_reported(monkeypatch, value):
    monkeypatch.setattr(settings, "AI_CREDENTIALS_KEY", value)
    assert credentials.is_configured() is False
    with pytest.raises(AICallError) as exc:
        credentials.encrypt_api_key(SECRET)
    assert exc.value.kind == "credentials"
    assert SECRET not in str(exc.value)


def test_undecryptable_key_raises_instead_of_returning_empty(
    credentials_key, monkeypatch
):
    token = credentials.encrypt_api_key(SECRET)
    monkeypatch.setattr(
        settings, "AI_CREDENTIALS_KEY", Fernet.generate_key().decode()
    )
    with pytest.raises(AICallError) as exc:
        credentials.decrypt_api_key(token)
    assert exc.value.kind == "credentials"


def test_short_keys_do_not_expose_a_suffix():
    assert credentials.key_suffix(SECRET) == "9876"
    assert credentials.key_suffix("short-key") is None


def test_target_repr_hides_the_key():
    assert SECRET not in repr(target())


# --- Chống SSRF -----------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://llm.example.com/v1",
        "https://llm.example.com:8443/v1",
        "https://user:pass@llm.example.com/v1",
        "https://llm.example.com/v1?x=1",
        "https://llm.example.com/v1#x",
        "https://llm.example.com\\@evil.test/v1",
        "https://llm.example.com/v1 x",
        "ftp://llm.example.com/v1",
        "https:///v1",
        "",
    ],
)
def test_malformed_custom_urls_are_rejected(url):
    with pytest.raises(AICallError) as exc:
        url_guard.normalize_base_url(url)
    assert exc.value.kind == "blocked"


def test_base_url_is_normalized():
    assert (
        url_guard.normalize_base_url(" https://LLM.example.com/v1/chat/completions/ ")
        == "https://llm.example.com/v1"
    )


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.1.1",
        "192.168.1.1",
        "100.64.0.1",  # Tailscale / CGNAT
        "169.254.169.254",  # metadata
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:10.0.0.1",
        "64:ff9b::a00:1",
        "64:ff9b:1::a00:1",
        "2002:a00:1::",
    ],
)
async def test_internal_addresses_are_blocked(monkeypatch, address):
    async def resolve(host, port):
        return ["93.184.216.34", address]

    monkeypatch.setattr(url_guard, "_resolve", resolve)
    with pytest.raises(AICallError) as exc:
        await url_guard.resolve_public("llm.example.com")
    assert exc.value.kind == "blocked"


async def test_custom_call_connects_to_the_checked_address(monkeypatch):
    seen = {}

    def handler(request):
        seen["host"] = request.url.host
        seen["header"] = request.headers["host"]
        seen["sni"] = request.extensions["sni_hostname"]
        return httpx.Response(200, json=openai_reply("ok"))

    use_transport(monkeypatch, handler)
    await ai_client.complete(target(), [{"role": "user", "content": "hi"}])
    assert seen == {
        "host": "93.184.216.34",
        "header": "llm.example.com",
        "sni": "llm.example.com",
    }


async def test_dns_change_between_save_and_call_is_blocked(monkeypatch):
    def handler(request):
        raise AssertionError("Không được gửi yêu cầu tới địa chỉ nội bộ")

    use_transport(monkeypatch, handler, addresses=("10.0.0.5",))
    with pytest.raises(AICallError) as exc:
        await ai_client.complete(target(), [{"role": "user", "content": "hi"}])
    assert exc.value.kind == "blocked"


async def test_redirects_are_not_followed(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/"})

    use_transport(monkeypatch, handler)
    with pytest.raises(AICallError):
        await ai_client.complete(target(), [{"role": "user", "content": "hi"}])
    assert len(calls) == 1


async def test_oversized_response_is_rejected(monkeypatch):
    monkeypatch.setattr(ai_client, "MAX_RESPONSE_BYTES", 100)
    use_transport(monkeypatch, lambda r: httpx.Response(200, content=b"x" * 101))
    with pytest.raises(AICallError) as exc:
        await ai_client.complete(target(), [{"role": "user", "content": "hi"}])
    assert exc.value.kind == "invalid_response"


async def test_env_gateway_may_be_internal(monkeypatch):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json=openai_reply("ok"))

    monkeypatch.setattr(ai_client, "_transport", lambda: httpx.MockTransport(handler))
    gateway = target(provider="env", base_url="http://omniroute:4000/v1", trusted=True)
    await ai_client.complete(gateway, [{"role": "user", "content": "hi"}])
    assert seen == ["http://omniroute:4000/v1/chat/completions"]


# --- Bộ gọi ---------------------------------------------------------------


def openai_reply(text, finish="stop", **usage):
    return {
        "model": "model-a-real",
        "choices": [{"message": {"content": text}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, **usage},
    }


async def capture(monkeypatch, call_target, reply, **kwargs):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=reply)

    use_transport(monkeypatch, handler)
    messages = [
        {"role": "system", "content": "Hệ thống"},
        {"role": "user", "content": "Chào"},
    ]
    return seen, await ai_client.complete(call_target, messages, **kwargs)


async def test_openai_style_request(monkeypatch):
    seen, result = await capture(
        monkeypatch,
        target(token_param="max_completion_tokens"),
        openai_reply("Xin chào"),
        temperature=0.2,
        max_tokens=300,
    )
    assert seen["body"] == {
        "model": "model-a",
        "messages": [
            {"role": "system", "content": "Hệ thống"},
            {"role": "user", "content": "Chào"},
        ],
        "temperature": 0.2,
        "max_completion_tokens": 300,
    }
    assert seen["headers"]["authorization"] == f"Bearer {SECRET}"
    assert (result.text, result.model) == ("Xin chào", "model-a-real")
    assert (result.tokens_prompt, result.tokens_completion) == (10, 5)
    assert result.truncated is False
    assert result.provider_cost is None


async def test_temperature_is_omitted_when_blank(monkeypatch):
    seen, _ = await capture(monkeypatch, target(), openai_reply("ok"))
    assert "temperature" not in seen["body"]
    assert "max_tokens" not in seen["body"]


async def test_anthropic_style_request(monkeypatch):
    reply = {
        "model": "claude-real",
        "content": [
            {"type": "thinking", "thinking": "..."},
            {"type": "text", "text": "Xin "},
            {"type": "text", "text": "chào"},
        ],
        "stop_reason": "max_tokens",
        "usage": {
            "input_tokens": 7,
            "cache_read_input_tokens": 3,
            "output_tokens": 4,
        },
    }
    seen, result = await capture(
        monkeypatch,
        target(provider="anthropic", api_style="anthropic"),
        reply,
        temperature=0.0,
    )
    assert seen["url"].endswith("/v1/messages")
    assert seen["headers"]["anthropic-version"] == "2026-10-21"
    assert "temperature" not in seen["body"]
    assert seen["body"]["system"] == "Hệ thống"
    assert seen["body"]["messages"] == [{"role": "user", "content": "Chào"}]
    assert seen["body"]["max_tokens"] > 0
    assert (result.text, result.truncated) == ("Xin chào", True)
    assert (result.tokens_prompt, result.tokens_completion) == (10, 4)


async def test_only_openrouter_cost_is_trusted(monkeypatch):
    _, custom = await capture(monkeypatch, target(), openai_reply("ok", cost=9))
    assert custom.provider_cost is None
    _, router = await capture(
        monkeypatch, target(provider="openrouter"), openai_reply("ok", cost=0.5)
    )
    assert router.provider_cost == 0.5


@pytest.mark.parametrize(
    "status,kind",
    [
        (401, "auth"),
        (403, "forbidden"),
        (404, "not_found"),
        (402, "quota"),
        (429, "quota"),
        (400, "bad_request"),
        (500, "upstream"),
    ],
)
async def test_errors_are_classified_without_leaking_the_key(
    monkeypatch, status, kind
):
    body = {"error": {"message": f"Incorrect API key provided: {SECRET} sk-abc***wxyz"}}
    use_transport(monkeypatch, lambda r: httpx.Response(status, json=body))
    with pytest.raises(AICallError) as exc:
        await ai_client.complete(
            target(provider="openai"), [{"role": "user", "content": "hi"}]
        )
    assert exc.value.kind == kind
    combined = f"{exc.value} {exc.value.detail}"
    assert SECRET not in combined
    assert "sk-abc" not in combined
    assert str(status) in exc.value.detail


async def test_custom_server_error_body_is_never_shown(monkeypatch):
    use_transport(monkeypatch, lambda r: httpx.Response(500, text="internal banner"))
    with pytest.raises(AICallError) as exc:
        await ai_client.complete(target(), [{"role": "user", "content": "hi"}])
    assert "internal banner" not in f"{exc.value} {exc.value.detail}"


@pytest.mark.parametrize("body", ["not json", "[]", '{"choices": []}'])
async def test_malformed_replies_are_reported(monkeypatch, body):
    use_transport(monkeypatch, lambda r: httpx.Response(200, text=body))
    with pytest.raises(AICallError) as exc:
        await ai_client.complete(target(), [{"role": "user", "content": "hi"}])
    assert exc.value.kind == "invalid_response"


async def test_list_models_accepts_both_shapes(monkeypatch):
    for body in ({"data": [{"id": "b"}, {"id": "a"}]}, [{"id": "b"}, {"id": "a"}]):
        use_transport(monkeypatch, lambda r, b=body: httpx.Response(200, json=b))
        assert await ai_client.list_models(target()) == ["a", "b"]


def test_presets_use_fixed_public_https_addresses():
    assert len(PRESETS) == 11
    assert PRESETS["xai"].base_url == "https://api.grok.com/v1"
    assert PRESETS["anthropic"].api_style == "anthropic"
    for preset in PRESETS.values():
        assert url_guard.normalize_base_url(preset.base_url) == preset.base_url
