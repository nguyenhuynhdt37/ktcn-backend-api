import math

from app.shared.ai import client
from app.shared.ai.errors import AICallError
from app.shared.ai.types import AIResult, AITarget

DIMENSIONS = 1536


def normalize_to_1536_dimensions(vector: list[float]) -> list[float]:
    """Thêm số 0 nếu thiếu chiều; cắt bớt rồi chuẩn hóa L2 nếu thừa chiều."""
    if len(vector) <= DIMENSIONS:
        return vector + [0.0] * (DIMENSIONS - len(vector))
    truncated = vector[:DIMENSIONS]
    norm = math.sqrt(sum(x * x for x in truncated))
    return [x / norm for x in truncated] if norm else truncated


async def embed(target: AITarget, text: str) -> tuple[list[float], AIResult]:
    data = await client.send(
        target, "POST", "/embeddings", {"input": text, "model": target.model}
    )
    try:
        raw = [float(x) for x in data["data"][0]["embedding"]]
        usage = data.get("usage") or {}
        tokens = usage.get("prompt_tokens")
        model = str(data.get("model") or target.model)[:100]
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise AICallError("invalid_response") from None
    vector = normalize_to_1536_dimensions(raw)
    return vector, AIResult(
        text=f"[Vector {len(raw)} chiều -> {len(vector)} chiều]",
        model=model,
        tokens_prompt=tokens if isinstance(tokens, int) else 0,
        tokens_completion=0,
    )
