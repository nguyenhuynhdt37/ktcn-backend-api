from functools import lru_cache

from app.shared.ai.service import AIService


@lru_cache
def get_ai_service() -> AIService:
    """FastAPI dependency trả về AIService dùng chung."""
    return AIService()


__all__ = ["AIService", "get_ai_service"]
