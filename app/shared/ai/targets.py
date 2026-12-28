"""Chọn kết nối và mô hình cho từng việc.

Đọc database ở mỗi lần gọi để thay đổi trên trang cấu hình có hiệu lực ngay ở mọi
tiến trình. Việc chưa có thiết lập thì dùng cổng mặc định trong .env.
"""

import uuid

from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.modules.ai_hub.models import AIConnection, AITaskSetting
from app.shared.ai import credentials
from app.shared.ai.errors import AICallError
from app.shared.ai.presets import CUSTOM_PROVIDER, ENV_SCOPE
from app.shared.ai.types import AITarget

CONFIGURABLE_TASKS = {"chatbot": "Chatbot", "translation": "Dịch bài"}
ENV_CONNECTION_NAME = "Cổng mặc định"


def setting_task(task: str) -> str:
    """Trợ lý SEO dùng chung thiết lập với dịch bài."""
    return "translation" if task == "seo" else task


def env_model(task: str) -> str:
    return settings.CHATBOT_MODEL if task == "chatbot" else settings.AI_DEFAULT_MODEL


def env_target(model: str) -> AITarget:
    return AITarget(
        connection_id=None,
        connection_name=ENV_CONNECTION_NAME,
        provider=ENV_SCOPE,
        price_scope=ENV_SCOPE,
        api_style="openai",
        base_url=f"{settings.AI_BASE_URL.rstrip('/')}/v1",
        token_param="max_tokens",
        api_key=settings.AI_API_KEY,
        model=model,
        trusted=True,
    )


def price_scope(provider: str, connection_id: uuid.UUID) -> str:
    if provider == CUSTOM_PROVIDER:
        return f"{CUSTOM_PROVIDER}:{connection_id}"
    return provider


def connection_target(connection: AIConnection, model: str) -> AITarget:
    problem: AICallError | None = None
    api_key = ""
    if not connection.is_enabled:
        problem = AICallError("disabled")
    elif connection.api_key_encrypted:
        try:
            api_key = credentials.decrypt_api_key(connection.api_key_encrypted)
        except AICallError as exc:
            problem = exc
    return AITarget(
        connection_id=connection.id,
        connection_name=connection.name,
        provider=connection.provider,
        price_scope=price_scope(connection.provider, connection.id),
        api_style=connection.api_style,
        base_url=connection.base_url,
        token_param=connection.token_param,
        api_key=api_key,
        model=model,
        problem=problem,
    )


async def resolve_target(task: str) -> AITarget:
    async with SessionLocal() as session:
        row = (
            await session.execute(
                select(AITaskSetting, AIConnection)
                .outerjoin(AIConnection, AITaskSetting.connection_id == AIConnection.id)
                .where(AITaskSetting.task == setting_task(task))
            )
        ).one_or_none()
    if row is None:
        return env_target(env_model(task))
    setting, connection = row
    target = (
        connection_target(connection, setting.model)
        if connection
        else env_target(setting.model)
    )
    return target.with_parameters(setting.temperature, setting.max_output_tokens)
