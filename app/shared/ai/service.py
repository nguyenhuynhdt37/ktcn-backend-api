import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from app.core.config import settings
from app.shared.ai import client
from app.shared.ai.embeddings import embed
from app.shared.ai.errors import AICallError
from app.shared.ai.targets import env_target, resolve_target
from app.shared.ai.types import AIResult, AITarget
from app.shared.ai.usage import save_call

MIN_OUTPUT_TOKENS = 10
MAX_OUTPUT_TOKENS = 32000


def _parameters(
    target: AITarget, task: str, temperature: float | None, max_tokens: int | None
) -> tuple[float | None, int | None]:
    """Kết hợp thiết lập đã lưu với tham số mặc định của nơi gọi."""
    if target.configured:
        limit = target.max_output_tokens
        if task == "seo":
            # Thiết lập dành cho dịch bài: SEO giữ độ sáng tạo riêng, chỉ nới giới hạn.
            temperature = None if target.temperature is None else temperature
            max_tokens = max(limit or 0, max_tokens or 0) or None
        else:
            temperature = target.temperature
            max_tokens = limit or max_tokens
    if max_tokens is not None:
        max_tokens = max(MIN_OUTPUT_TOKENS, min(max_tokens, MAX_OUTPUT_TOKENS))
    return temperature, max_tokens


def _reject_unusable(result: AIResult, task: str) -> None:
    if task == "connection_test":
        return  # Có phản hồi hợp lệ là đủ để biết kết nối dùng được.
    if result.refused:
        raise AICallError("refused")
    if not result.text.strip():
        raise AICallError("truncated" if result.truncated else "empty")
    if result.truncated and task == "translation":
        raise AICallError("truncated")


class AIService:
    """Lối vào chung cho mọi cuộc gọi AI: chọn kết nối, gọi và ghi nhật ký."""

    async def _logged_call(
        self,
        target: AITarget,
        task: str,
        prompt: str,
        call: Callable[[], Awaitable[AIResult]],
        user_id: uuid.UUID | None,
        username: str | None,
    ) -> AIResult:
        started = time.monotonic()
        result: AIResult | None = None
        error: AICallError | None = None
        try:
            result = await call()
            _reject_unusable(result, task)
            return result
        except AICallError as exc:
            error = exc
            logger.warning(
                f"AI call failed | task={task} | connection={target.connection_name}"
                f" | model={target.model} | {exc.kind}"
            )
            raise
        finally:
            if result is not None or error is not None:
                await save_call(
                    target,
                    task=task,
                    prompt=prompt,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    result=result,
                    error=error,
                    user_id=user_id,
                    username=username,
                )

    async def generate_text(
        self,
        prompt: str,
        system_instruction: str | None = None,
        history: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        *,
        task: str,
        target: AITarget | None = None,
        user_id: uuid.UUID | None = None,
        username: str | None = None,
        response_meta: dict[str, Any] | None = None,
    ) -> str:
        """Sinh văn bản bằng kết nối của `task`, hoặc `target` nếu đã chọn sẵn.

        Mọi thất bại, kể cả câu trả lời rỗng, đều báo bằng `AICallError`.
        """
        chosen = target or await resolve_target(task)
        temperature, max_tokens = _parameters(chosen, task, temperature, max_tokens)
        messages: list[dict[str, Any]] = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.extend(history or [])
        messages.append({"role": "user", "content": prompt})

        result = await self._logged_call(
            chosen,
            task,
            prompt,
            lambda: client.complete(
                chosen, messages, temperature=temperature, max_tokens=max_tokens
            ),
            user_id,
            username,
        )
        if response_meta is not None:
            response_meta["actual_model"] = result.model
        return result.text

    async def generate_embedding(
        self,
        text: str,
        model: str | None = None,
        user_id: uuid.UUID | None = None,
        username: str | None = None,
        response_meta: dict[str, Any] | None = None,
    ) -> list[float]:
        """Tạo vector 1536 chiều qua cổng mặc định trong .env."""
        target = env_target(model or settings.AI_EMBEDDING_MODEL)
        vector: list[float] = []

        async def call() -> AIResult:
            nonlocal vector
            vector, result = await embed(target, text)
            return result

        result = await self._logged_call(
            target, "embedding", text, call, user_id, username
        )
        if response_meta is not None:
            response_meta["actual_model"] = result.model
        return vector

    async def list_models(self) -> list[dict[str, Any]]:
        """Danh sách mô hình của cổng mặc định; rỗng nếu cổng không trả lời."""
        try:
            names = await client.list_models(env_target(settings.AI_DEFAULT_MODEL))
        except AICallError as exc:
            logger.warning(f"Could not list gateway models: {exc.kind}")
            return []
        return [{"id": name} for name in names]
