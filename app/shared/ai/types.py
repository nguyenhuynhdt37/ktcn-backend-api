import uuid
from dataclasses import dataclass, field, replace

from app.shared.ai.errors import AICallError


@dataclass(frozen=True)
class AITarget:
    """Đích của một cuộc gọi AI: kết nối, mô hình và tham số đã chọn."""

    connection_id: uuid.UUID | None
    connection_name: str
    provider: str
    price_scope: str
    api_style: str
    base_url: str
    token_param: str
    api_key: str = field(repr=False)
    model: str
    # Chỉ cổng cấu hình trong .env được bỏ qua bước chặn địa chỉ nội bộ.
    trusted: bool = False
    # False: chưa có thiết lập trong database, dùng tham số mặc định của nơi gọi.
    configured: bool = False
    temperature: float | None = None
    max_output_tokens: int | None = None
    # Lý do kết nối không dùng được (đang tắt, không đọc được khóa...).
    problem: AICallError | None = None

    def with_parameters(
        self, temperature: float | None, max_output_tokens: int | None
    ) -> "AITarget":
        """Gắn tham số đã lưu trên trang cấu hình."""
        return replace(
            self,
            configured=True,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )

    @property
    def cache_scope(self) -> str:
        return f"{self.connection_id or 'env'}:{self.model}"


@dataclass(frozen=True)
class AIResult:
    text: str
    model: str
    tokens_prompt: int
    tokens_completion: int
    truncated: bool = False
    refused: bool = False
    # Chi phí USD do nhà cung cấp trả về, nếu có.
    provider_cost: float | None = None
