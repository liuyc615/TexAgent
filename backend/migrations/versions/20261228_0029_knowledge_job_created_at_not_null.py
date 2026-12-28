"""Require a creation timestamp for every knowledge job.

Revision ID: 20261228_0029
Revises: 20261227_0028
"""
from alembic import op
import sqlalchemy as sa

revision = "20261228_0029"
down_revision = "20261227_0028"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column(
        "knowledge_jobs",
        "created_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
    )


def downgrade():
    op.alter_column(
        "knowledge_jobs",
        "created_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=True,
    )
