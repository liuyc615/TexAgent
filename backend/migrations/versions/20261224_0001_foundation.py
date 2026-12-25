"""Create the initial batch and user tables.

Revision ID: 20261224_0001
Revises:
Create Date: 2026-12-24
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261224_0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "demo_batches",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("template_id", sa.String(), nullable=False),
        sa.Column("mode", sa.String(), server_default="mock", nullable=False),
        sa.Column("purpose", sa.String(), server_default="demo", nullable=False),
        sa.Column("is_synthetic", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("initial_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone", sa.String(), server_default="Asia/Shanghai", nullable=False),
        sa.Column("status", sa.String(), server_default="active", nullable=False),
        sa.Column("created_by", sa.String(), server_default="system", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_demo_batches"),
        sa.CheckConstraint("mode IN ('mock', 'live')", name="ck_demo_batches_mode"),
        sa.CheckConstraint("purpose IN ('demo', 'evaluation', 'preview')", name="ck_demo_batches_purpose"),
        sa.CheckConstraint("status IN ('active', 'frozen', 'archived')", name="ck_demo_batches_status"),
    )
    op.create_index(
        "ix_demo_batches_purpose_status_created_at",
        "demo_batches",
        ["purpose", "status", "created_at"],
    )

    op.create_table(
        "users",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("system_access", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default="1", nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE", name="fk_users_batch_id_demo_batches"),
        sa.PrimaryKeyConstraint("batch_id", "id", name="pk_users"),
        sa.CheckConstraint("role IN ('agent', 'manager', 'quality', 'sales', 'planner')", name="ck_users_role"),
    )
    op.create_index("ix_users_batch_role_active", "users", ["batch_id", "role", "active"])


def downgrade() -> None:
    op.drop_index("ix_users_batch_role_active", table_name="users")
    op.drop_table("users")
    op.drop_index("ix_demo_batches_purpose_status_created_at", table_name="demo_batches")
    op.drop_table("demo_batches")
