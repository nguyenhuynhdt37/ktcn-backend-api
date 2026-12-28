import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SpendPeriod = Literal["day", "month", "year", "all"]
ModelType = Literal["chat", "embedding"]
LogStatus = Literal["SUCCESS", "FAILED"]
# "legacy": cuộc gọi trước khi hệ thống ghi loại việc
LogTask = Literal[
    "chatbot",
    "translation",
    "seo",
    "playground",
    "embedding",
    "connection_test",
    "legacy",
]


class AIConnectionOption(BaseModel):
    """Kết nối để chọn trong Playground; không kèm địa chỉ hay khóa."""

    id: uuid.UUID | None = Field(description="None là cổng mặc định")
    name: str
    models: list[str] = Field(description="Mô hình đang chọn hoặc đã từng gọi")


class AISettingsResponse(BaseModel):
    active_model: str = Field(..., description="Mô hình đang dùng để dịch bài")
    active_embedding_model: str = Field(..., description="Mô hình embedding trong .env")
    chat_models: list[dict[str, Any]] = Field(
        ..., description="Mô hình chat của cổng mặc định"
    )
    embedding_models: list[dict[str, Any]] = Field(
        ..., description="Mô hình embedding của cổng mặc định"
    )
    embedding_priority_list: list[str] = []
    connections: list[AIConnectionOption]
    log_models: list[str] = Field(..., description="Mô hình có trong nhật ký")


class AIPlaygroundRequest(BaseModel):
    connection_id: uuid.UUID | None = Field(None, description="None là cổng mặc định")
    model: str = Field(..., min_length=1, max_length=100)
    prompt: str = Field(..., min_length=1)
    system_prompt: str | None = None
    temperature: float | None = Field(0.7, description="None: không gửi tham số này")
    max_tokens: int | None = Field(150, description="Giới hạn số token trả về")


class AIPlaygroundResponse(BaseModel):
    response: str
    latency_ms: int
    actual_model: str = Field(..., description="Mô hình thật đã trả lời")


class AILogItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID | None = None
    username: str | None = None
    task: str | None = None
    connection_name: str | None = None
    requested_model: str | None = None
    model: str
    prompt: str
    response: str | None = None
    tokens_prompt: int
    tokens_completion: int
    cost: float
    cost_source: str | None = None
    latency_ms: int
    status: str
    error_message: str | None = None
    created_at: datetime


class AILogListResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[AILogItem]


class AIUsage(BaseModel):
    total_cost: float = 0  # USD
    total_tokens: int = 0
    total_requests: int = 0


class AISpendItem(AIUsage):
    label: str = Field(..., description="YYYY-MM-DD, YYYY-MM hoặc YYYY, giờ Việt Nam")


class AIUserSpendItem(AIUsage):
    user_id: uuid.UUID | None = None
    username: str | None = None
    full_name: str | None = None


class AITaskSpendItem(AIUsage):
    task: str


class AIModelSpendItem(AIUsage):
    model: str


class AISpendTotals(AIUsage):
    failed_requests: int = 0
    unpriced_requests: int = Field(0, description="Chưa có đơn giá nên chưa tính tiền")
    legacy_requests: int = Field(0, description="Ước tính theo bảng giá cũ")


class AISpendResponse(BaseModel):
    totals: AISpendTotals
    time_series: list[AISpendItem]
    user_spend: list[AIUserSpendItem]
    task_spend: list[AITaskSpendItem]
    model_spend: list[AIModelSpendItem]


class AIEmbeddingPlaygroundRequest(BaseModel):
    model: str = Field(..., min_length=1, max_length=100)
    input: str = Field(..., min_length=1)


class AIEmbeddingPlaygroundResponse(BaseModel):
    embedding: list[float]
    dimensions: int
    latency_ms: int
    actual_model: str = Field(..., description="Mô hình thật đã trả lời")
