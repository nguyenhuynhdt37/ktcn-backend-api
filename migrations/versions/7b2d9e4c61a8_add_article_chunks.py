"""Add article_chunks: searchable article passages for the chatbot."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "7b2d9e4c61a8"
down_revision = "3c8e5a7d9f14"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "article_chunks",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "translation_id",
            sa.Uuid(),
            sa.ForeignKey("article_translations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("search_vector", postgresql.TSVECTOR(), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("translation_id", "position", name="uq_article_chunks_translation_position"),
    )


def downgrade() -> None:
    op.drop_table("article_chunks")
