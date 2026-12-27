"""Persist rolling model budget reservations across batches.

Revision ID: 20261227_0027
Revises: 20261227_0026
Create Date: 2026-12-27 12:00:00
"""
from collections.abc import Sequence
from typing import Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20261227_0027"
down_revision: Union[str, None] = "20261227_0026"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "model_budget_reservations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("amount_cny", sa.Numeric(18, 12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("amount_cny >= 0", name="ck_model_budget_reservation_amount"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", name="uq_model_budget_reservation_run"),
    )
    op.create_index("ix_model_budget_reservations_created_at", "model_budget_reservations", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_model_budget_reservations_created_at", table_name="model_budget_reservations")
    op.drop_table("model_budget_reservations")
