"""Configure program and article permissions per faculty account."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "7d6a4f1c2b90"
down_revision = "06b1c9e42d7a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("can_manage_programs", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.add_column("users", sa.Column("article_category_ids", postgresql.ARRAY(sa.Uuid())))


def downgrade() -> None:
    op.drop_column("users", "article_category_ids")
    op.drop_column("users", "can_manage_programs")
