"""Add optional local BGE knowledge vectors.

Revision ID: 20261224_0004
Revises: 20261224_0003
Create Date: 2026-12-24
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "20261224_0004"
down_revision: Union[str, None] = "20261224_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("knowledge_versions", sa.Column("embedding", Vector(512), nullable=True))
    op.add_column("knowledge_versions", sa.Column("embedding_model", sa.String(), nullable=True))
    op.create_index(
        "ix_knowledge_embedding_hnsw",
        "knowledge_versions",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_where=sa.text("status = 'published' AND embedding IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_knowledge_embedding_hnsw", table_name="knowledge_versions")
    op.drop_column("knowledge_versions", "embedding_model")
    op.drop_column("knowledge_versions", "embedding")
