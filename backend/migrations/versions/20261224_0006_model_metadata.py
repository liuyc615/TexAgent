"""Persist model usage, pricing snapshots and safe fallback metadata.

Revision ID: 20261224_0006
Revises: 20261224_0005
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261224_0006"
down_revision = "20261224_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("model_metadata", postgresql.JSONB(), server_default="{}", nullable=False))


def downgrade() -> None:
    op.drop_column("ai_runs", "model_metadata")
