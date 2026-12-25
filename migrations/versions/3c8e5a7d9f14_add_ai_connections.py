"""Add AI connections, per-task settings, model prices and request log details."""

import sqlalchemy as sa
from alembic import op

revision = "3c8e5a7d9f14"
down_revision = "ea28c17b6d40"
branch_labels = None
depends_on = None


def _base_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def _user_column(name: str) -> sa.Column:
    return sa.Column(name, sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"))


def upgrade() -> None:
    op.create_table(
        "ai_connections",
        *_base_columns(),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("api_style", sa.String(20), nullable=False),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("token_param", sa.String(30), nullable=False),
        sa.Column("api_key_encrypted", sa.Text()),
        sa.Column("api_key_last4", sa.String(4)),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("last_test_at", sa.DateTime(timezone=True)),
        sa.Column("last_test_ok", sa.Boolean()),
        sa.Column("last_test_message", sa.String(500)),
        _user_column("created_by"),
        _user_column("updated_by"),
    )
    op.create_table(
        "ai_task_settings",
        *_base_columns(),
        sa.Column("task", sa.String(30), nullable=False, unique=True),
        sa.Column(
            "connection_id",
            sa.Uuid(),
            sa.ForeignKey("ai_connections.id", ondelete="RESTRICT"),
        ),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("temperature", sa.Float()),
        sa.Column("max_output_tokens", sa.Integer()),
        _user_column("updated_by"),
    )
    op.create_index(
        "ix_ai_task_settings_connection_id", "ai_task_settings", ["connection_id"]
    )
    op.create_table(
        "ai_model_prices",
        *_base_columns(),
        sa.Column("price_scope", sa.String(60), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("input_per_1m", sa.Numeric(12, 6), nullable=False),
        sa.Column("output_per_1m", sa.Numeric(12, 6), nullable=False),
        _user_column("updated_by"),
        sa.UniqueConstraint(
            "price_scope", "model", name="uq_ai_model_prices_scope_model"
        ),
    )

    op.add_column("ai_request_logs", sa.Column("task", sa.String(30)))
    op.add_column("ai_request_logs", sa.Column("connection_id", sa.Uuid()))
    op.create_foreign_key(
        "ai_request_logs_connection_id_fkey",
        "ai_request_logs",
        "ai_connections",
        ["connection_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("ai_request_logs", sa.Column("connection_name", sa.String(100)))
    op.add_column("ai_request_logs", sa.Column("requested_model", sa.String(100)))
    op.add_column("ai_request_logs", sa.Column("cost_source", sa.String(20)))
    op.create_index(
        "ix_ai_request_logs_connection_id", "ai_request_logs", ["connection_id"]
    )
    op.create_index("ix_ai_request_logs_created_at", "ai_request_logs", ["created_at"])
    op.create_index(
        "ix_ai_request_logs_task_created_at", "ai_request_logs", ["task", "created_at"]
    )
    # Chi phí cũ tính theo bảng giá viết cứng trong mã: giữ nguyên, chỉ đánh dấu.
    op.execute("UPDATE ai_request_logs SET cost_source = 'legacy'")

    # Giữ mô hình dịch từng nằm trong app/core/ai_settings.json.
    op.execute(
        """
        INSERT INTO ai_task_settings
            (id, created_at, updated_at, task, connection_id, model, temperature)
        VALUES
            (gen_random_uuid(), now(), now(), 'translation', NULL,
             'openrouter-model', 0)
        """
    )


def downgrade() -> None:
    op.drop_index("ix_ai_request_logs_task_created_at", table_name="ai_request_logs")
    op.drop_index("ix_ai_request_logs_created_at", table_name="ai_request_logs")
    op.drop_index("ix_ai_request_logs_connection_id", table_name="ai_request_logs")
    op.drop_constraint(
        "ai_request_logs_connection_id_fkey", "ai_request_logs", type_="foreignkey"
    )
    for column in (
        "cost_source",
        "requested_model",
        "connection_name",
        "connection_id",
        "task",
    ):
        op.drop_column("ai_request_logs", column)
    op.drop_table("ai_model_prices")
    op.drop_index("ix_ai_task_settings_connection_id", table_name="ai_task_settings")
    op.drop_table("ai_task_settings")
    op.drop_table("ai_connections")
