import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models.base import BaseModel


class AIConnection(BaseModel):
    """Kết nối tới một nhà cung cấp AI; khóa API được mã hóa."""

    __tablename__ = "ai_connections"

    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    api_style: Mapped[str] = mapped_column(String(20), nullable=False)
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    token_param: Mapped[str] = mapped_column(String(30), nullable=False)
    api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    api_key_last4: Mapped[str | None] = mapped_column(String(4))
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_test_message: Mapped[str | None] = mapped_column(String(500))

    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class AITaskSetting(BaseModel):
    """Kết nối và mô hình dùng cho một việc; không có dòng nghĩa là theo .env."""

    __tablename__ = "ai_task_settings"

    task: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    # NULL: cổng mặc định trong .env
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_connections.id", ondelete="RESTRICT"), index=True
    )
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    # NULL: không gửi temperature
    temperature: Mapped[float | None] = mapped_column(Float)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class AIModelPrice(BaseModel):
    """Đơn giá USD trên 1 triệu token do superadmin nhập."""

    __tablename__ = "ai_model_prices"
    __table_args__ = (
        UniqueConstraint("price_scope", "model", name="uq_ai_model_prices_scope_model"),
    )

    # Mã nhà cung cấp, "custom:<id>" hoặc "env"
    price_scope: Mapped[str] = mapped_column(String(60), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    input_per_1m: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    output_per_1m: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class AIRequestLog(BaseModel):
    """
    Model lưu trữ nhật ký cuộc gọi AI phục vụ thống kê chi phí và lịch sử.
    """

    __tablename__ = "ai_request_logs"
    __table_args__ = (
        Index("ix_ai_request_logs_created_at", "created_at"),
        Index("ix_ai_request_logs_task_created_at", "task", "created_at"),
    )

    # Thông tin người dùng thực hiện (nullable nếu hệ thống tự chạy)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    username: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # chatbot, translation, seo, playground, embedding, connection_test; dòng cũ: NULL
    task: Mapped[str | None] = mapped_column(String(30))
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_connections.id", ondelete="SET NULL"), index=True
    )
    connection_name: Mapped[str | None] = mapped_column(String(100))
    requested_model: Mapped[str | None] = mapped_column(String(100))

    # Chi tiết cuộc gọi; `model` là mô hình thật đã trả lời
    model: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    response: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Đo lường token và chi phí
    tokens_prompt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_completion: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # provider, price_table, none (chưa có giá), legacy (bảng giá cũ trong mã);
    # NULL: cuộc gọi lỗi, không phát sinh token
    cost_source: Mapped[str | None] = mapped_column(String(20))

    # Hiệu năng & Trạng thái
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    # SUCCESS, FAILED
    status: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
