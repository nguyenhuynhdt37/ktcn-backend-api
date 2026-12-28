"""Gọi nhà cung cấp AI theo chuẩn OpenAI Chat Completions hoặc Anthropic Messages."""

import asyncio
import json
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.shared.ai import url_guard
from app.shared.ai.errors import AICallError, AIErrorKind
from app.shared.ai.presets import CUSTOM_PROVIDER
from app.shared.ai.types import AIResult, AITarget

ANTHROPIC_VERSION = "2026-10-21"
# Anthropic bắt buộc có max_tokens; đủ cho một bài viết dài.
ANTHROPIC_DEFAULT_MAX_TOKENS = 16000
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_MODELS = 1000
_TOTAL_TIMEOUT = 120.0
_LIST_TIMEOUT = 15.0
_TIMEOUT = httpx.Timeout(60.0, connect=10.0)

_STATUS_KINDS: dict[int, AIErrorKind] = {
    400: "bad_request",
    401: "auth",
    402: "quota",
    403: "forbidden",
    404: "not_found",
    422: "bad_request",
    429: "quota",
}
_KEY_LIKE = re.compile(
    r"(Bearer\s+\S+|\b(?:sk|gsk|csk|xai|key)[-_][\w*.\-]{4,}|\bAIza[\w*\-]{4,})",
    re.IGNORECASE,
)


def redact(text: str, api_key: str) -> str:
    if api_key:
        text = text.replace(api_key, "[ĐÃ ẨN]")
    return _KEY_LIKE.sub("[ĐÃ ẨN]", text)


def _transport() -> httpx.AsyncBaseTransport | None:
    return None


async def send(
    target: AITarget, method: str, path: str, payload: dict[str, Any] | None = None
) -> Any:
    if target.problem is not None:
        raise target.problem
    headers = {"Accept": "application/json"}
    if target.api_key:
        headers["Authorization"] = f"Bearer {target.api_key}"
    if target.api_style == "anthropic":
        headers["anthropic-version"] = ANTHROPIC_VERSION

    try:
        async with asyncio.timeout(_TOTAL_TIMEOUT if payload else _LIST_TIMEOUT):
            status, body = await _request(target, method, path, headers, payload)
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as exc:
        raise AICallError("network", detail=type(exc).__name__) from None

    if status != 200:
        raise _status_error(target, status, body)
    try:
        return json.loads(body)
    except ValueError:
        raise AICallError("invalid_response", detail="Không phải JSON") from None


async def _request(
    target: AITarget,
    method: str,
    path: str,
    headers: dict[str, str],
    payload: dict[str, Any] | None,
) -> tuple[int, bytes]:
    url = f"{target.base_url}{path}"
    if target.trusted:
        attempts = [url]
        extensions: dict[str, Any] = {}
    else:
        # Kết nối thẳng tới IP vừa kiểm tra để DNS không thể đổi giữa hai bước;
        # chứng chỉ vẫn được xác thực theo tên miền qua SNI.
        parts = urlsplit(url)
        host = parts.hostname or ""
        addresses = await url_guard.resolve_public(host)
        attempts = [
            f"https://{f'[{a}]' if ':' in a else a}{parts.path}"
            + (f"?{parts.query}" if parts.query else "")
            for a in addresses
        ]
        headers = {**headers, "Host": host}
        extensions = {"sni_hostname": host}

    async with httpx.AsyncClient(
        transport=_transport(),
        timeout=_TIMEOUT,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        for index, attempt in enumerate(attempts):
            request = client.build_request(
                method, attempt, headers=headers, json=payload, extensions=extensions
            )
            try:
                response = await client.send(request, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index == len(attempts) - 1:
                    raise
                continue
            try:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise AICallError("invalid_response", detail="Phản hồi quá lớn")
                return response.status_code, bytes(body)
            finally:
                await response.aclose()
    raise AICallError("network")


def _status_error(target: AITarget, status: int, body: bytes) -> AICallError:
    kind = _STATUS_KINDS.get(status, "upstream")
    detail = f"HTTP {status}"
    if target.provider != CUSTOM_PROVIDER:
        text = body[:4000].decode("utf-8", "replace").replace("\x00", "")
        detail = f"{detail}: {redact(text, target.api_key)[:800]}"
    return AICallError(kind, detail=detail)


def _tokens(value: Any) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def _openrouter_cost(usage: dict[str, Any]) -> float | None:
    cost = usage.get("cost")
    if not isinstance(cost, int | float) or cost < 0:
        return None
    if usage.get("is_byok"):
        # Dùng khóa riêng của nhà cung cấp: `cost` chỉ là phí của OpenRouter.
        details = usage.get("cost_details") or {}
        upstream = details.get("upstream_inference_cost")
        if not isinstance(upstream, int | float):
            return None
        cost += upstream
    return float(cost)


async def complete(
    target: AITarget,
    messages: Sequence[dict[str, Any]],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> AIResult:
    if target.api_style == "anthropic":
        return await _complete_anthropic(target, messages, max_tokens)

    payload: dict[str, Any] = {"model": target.model, "messages": list(messages)}
    if temperature is not None:
        payload["temperature"] = temperature
    if max_tokens is not None:
        payload[target.token_param] = max_tokens
    data = await send(target, "POST", "/chat/completions", payload)
    try:
        choice = data["choices"][0]
        content = choice["message"].get("content") or ""
        usage = data.get("usage") or {}
        return AIResult(
            text=str(content).replace("\x00", ""),
            model=str(data.get("model") or target.model)[:100],
            tokens_prompt=_tokens(usage.get("prompt_tokens")),
            tokens_completion=_tokens(usage.get("completion_tokens")),
            truncated=choice.get("finish_reason") == "length",
            refused=choice.get("finish_reason") == "content_filter",
            provider_cost=(
                _openrouter_cost(usage) if target.provider == "openrouter" else None
            ),
        )
    except (AttributeError, IndexError, KeyError, TypeError):
        raise AICallError("invalid_response") from None


async def _complete_anthropic(
    target: AITarget, messages: Sequence[dict[str, Any]], max_tokens: int | None
) -> AIResult:
    # Không gửi temperature: phiên bản API này trả lỗi 400 nếu có tham số đó.
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    payload: dict[str, Any] = {
        "model": target.model,
        "max_tokens": max_tokens or ANTHROPIC_DEFAULT_MAX_TOKENS,
        "messages": [m for m in messages if m["role"] != "system"],
    }
    if system:
        payload["system"] = system
    data = await send(target, "POST", "/messages", payload)
    try:
        usage = data.get("usage") or {}
        return AIResult(
            text="".join(
                str(block["text"])
                for block in data["content"]
                if block.get("type") == "text"
            ).replace("\x00", ""),
            model=str(data.get("model") or target.model)[:100],
            tokens_prompt=sum(
                _tokens(usage.get(name))
                for name in (
                    "input_tokens",
                    "cache_creation_input_tokens",
                    "cache_read_input_tokens",
                )
            ),
            tokens_completion=_tokens(usage.get("output_tokens")),
            truncated=data.get("stop_reason") == "max_tokens",
            refused=data.get("stop_reason") == "refusal",
        )
    except (AttributeError, KeyError, TypeError):
        raise AICallError("invalid_response") from None


async def list_models(target: AITarget) -> list[str]:
    path = "/models?limit=1000" if target.api_style == "anthropic" else "/models"
    data = await send(target, "GET", path)
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise AICallError("invalid_response")
    names = {str(i["id"])[:100] for i in items if isinstance(i, dict) and i.get("id")}
    return sorted(names)[:MAX_MODELS]
