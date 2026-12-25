"""Track ticket origin and human action audit events.

Revision ID: 20261224_0005
Revises: 20261224_0004
Create Date: 2026-12-24
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261224_0005"
down_revision: Union[str, None] = "20261224_0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tickets", sa.Column("source_type", sa.String(), server_default="fixture", nullable=False))
    # Recover pre-migration customer-confirmed tickets from durable action
    # records instead of guessing their origin from IDs or creation dates.
    op.execute("""
        UPDATE tickets SET source_type = 'created'
        FROM idempotency_records
        WHERE idempotency_records.operation = 'confirm_ticket'
          AND idempotency_records.resource_id = tickets.id
    """)
    op.create_check_constraint("ck_tickets_source_type", "tickets", "source_type IN ('fixture', 'created')")
    op.create_table(
        "audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action_id", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), nullable=False),
        sa.Column("actor_role", sa.String(), nullable=False),
        sa.Column("action_type", sa.String(), nullable=False),
        sa.Column("resource_type", sa.String(), nullable=False),
        sa.Column("resource_id", sa.String(), nullable=False),
        sa.Column("result", sa.String(), nullable=False),
        sa.Column("details", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_logs_batch_resource_created", "audit_logs", ["batch_id", "resource_type", "resource_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_audit_logs_batch_resource_created", table_name="audit_logs")
    op.drop_table("audit_logs")
    op.drop_constraint("ck_tickets_source_type", "tickets", type_="check")
    op.drop_column("tickets", "source_type")
