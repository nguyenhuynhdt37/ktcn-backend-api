"""add role and department_id to users

Revision ID: c8d9e0f1a2b3
Revises: a7c1d2e3f4b5
Create Date: 2026-12-06 03:20:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c8d9e0f1a2b3"
down_revision: Union[str, Sequence[str], None] = "a7c1d2e3f4b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "role",
            sa.String(length=30),
            nullable=False,
            server_default="collaborator",
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "department_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )
    op.create_foreign_key(
        "fk_users_department_id_departments",
        "users",
        "departments",
        ["department_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("idx_users_role", "users", ["role"])
    op.create_index("idx_users_department_id", "users", ["department_id"])

    # Data migration for existing users
    op.execute(
        """
        UPDATE users
        SET role = CASE
            WHEN username = 'superadmin' THEN 'super_admin'
            WHEN is_admin = true THEN 'admin'
            ELSE 'collaborator'
        END
        """
    )
    op.execute(
        """
        UPDATE users
        SET is_admin = (role IN ('super_admin', 'admin'))
        """
    )

    op.create_check_constraint(
        "chk_users_role",
        "users",
        "role IN ('super_admin', 'admin', 'faculty_admin', 'collaborator')",
    )


def downgrade() -> None:
    op.drop_constraint("chk_users_role", "users", type_="check")
    op.drop_index("idx_users_department_id", table_name="users")
    op.drop_index("idx_users_role", table_name="users")
    op.drop_constraint(
        "fk_users_department_id_departments", "users", type_="foreignkey"
    )
    op.drop_column("users", "department_id")
    op.drop_column("users", "role")
