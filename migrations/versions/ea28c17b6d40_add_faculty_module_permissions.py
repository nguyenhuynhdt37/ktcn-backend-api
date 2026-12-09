"""Store individually configurable faculty module permissions."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ea28c17b6d40"
down_revision = "7d6a4f1c2b90"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("faculty_permissions", postgresql.ARRAY(sa.String(16))))


def downgrade() -> None:
    op.drop_column("users", "faculty_permissions")
