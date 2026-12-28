import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)

ApiStyle = Literal["openai", "anthropic"]
TokenParam = Literal["max_tokens", "max_completion_tokens"]
ConfigurableTask = Literal["chatbot", "translation"]

MAX_KEY_LENGTH = 500


def _clean_key(value: SecretStr) -> SecretStr:
    # Thông báo lỗi không được chứa giá trị đã nhập.
    key = value.get_secret_value().strip()
    if len(key) > MAX_KEY_LENGTH:
        raise ValueError("Khóa API quá dài")
    if not all("!" <= char <= "~" for char in key):
        raise ValueError("Khóa API chứa ký tự không hợp lệ")
    return SecretStr(key)


ApiKey = Annotated[SecretStr, AfterValidator(_clean_key)]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]


class ConnectionDraft(BaseModel):
    """Thông tin đủ để gọi thử, chưa cần lưu."""

    provider: str = Field(max_length=30)
    # Ba trường dưới chỉ dùng cho loại tự cấu hình; mẫu có sẵn lấy từ backend.
    base_url: str | None = Field(None, max_length=500)
    api_style: ApiStyle = "openai"
    token_param: TokenParam = "max_tokens"
    api_key: ApiKey | None = None


class ConnectionCreate(ConnectionDraft):
    name: Name
    is_enabled: bool = True


class ConnectionUpdate(BaseModel):
    """Trường không gửi lên được giữ nguyên; `api_key` trống nghĩa là giữ khóa cũ."""

    name: Name | None = None
    provider: str | None = Field(None, max_length=30)
    base_url: str | None = Field(None, max_length=500)
    api_style: ApiStyle | None = None
    token_param: TokenParam | None = None
    api_key: ApiKey | None = None
    is_enabled: bool | None = None


class ConnectionDraftTest(ConnectionDraft):
    model: Name


class ConnectionTestRequest(BaseModel):
    model: Name


class ConnectionTestResult(BaseModel):
    ok: bool
    message: str
    latency_ms: int


class ConnectionModels(BaseModel):
    models: list[str]


class ConnectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    provider: str
    api_style: str
    base_url: str
    token_param: str
    has_key: bool
    api_key_last4: str | None
    needs_new_key: bool
    is_enabled: bool
    last_test_at: datetime | None
    last_test_ok: bool | None
    last_test_message: str | None
    used_by: list[str]


class TaskSettingUpdate(BaseModel):
    # None: cổng mặc định trong .env
    connection_id: uuid.UUID | None
    model: Name
    temperature: float | None = Field(None, ge=0, le=2)
    max_output_tokens: int | None = Field(None, ge=10, le=32000)


class TaskSettingResponse(BaseModel):
    task: str
    label: str
    configured: bool
    connection_id: uuid.UUID | None
    model: str
    temperature: float | None
    max_output_tokens: int | None
    env_model: str
    last_call_at: datetime | None
    last_call_ok: bool | None
    last_call_message: str | None


class ProviderPresetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    label: str
    base_url: str
    key_url: str
    api_style: str
    token_param: str
    lists_models: bool


class AIConfigResponse(BaseModel):
    can_store_keys: bool
    env_has_key: bool
    presets: list[ProviderPresetResponse]
    connections: list[ConnectionResponse]
    tasks: list[TaskSettingResponse]


class ModelPriceUpdate(BaseModel):
    """USD trên 1 triệu token; bỏ trống cả hai để xóa đơn giá."""

    price_scope: str = Field(max_length=60)
    model: Name
    input_per_1m: Decimal | None = Field(None, ge=0, lt=1_000_000)
    output_per_1m: Decimal | None = Field(None, ge=0, lt=1_000_000)

    @model_validator(mode="after")
    def _both_or_neither(self) -> Self:
        if (self.input_per_1m is None) != (self.output_per_1m is None):
            raise ValueError("Cần nhập cả giá đầu vào và đầu ra")
        return self


class ModelPriceResponse(BaseModel):
    price_scope: str
    scope_label: str
    model: str
    has_price: bool
    input_per_1m: float | None
    output_per_1m: float | None
    unpriced_calls: int
