"""Support pinning department galleries.

Revision ID: 06b1c9e42d7a
Revises: c8d9e0f1a2b3
"""

from alembic import op
import sqlalchemy as sa

revision = "06b1c9e42d7a"
down_revision = "c8d9e0f1a2b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "department_galleries",
        sa.Column("is_pinned", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("department_galleries", "is_pinned")
