"""Add LangGraph run and trace persistence.

Revision ID: 20261224_0003
Revises: 20261224_0002
Create Date: 2026-12-24
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261224_0003"
down_revision: Union[str, None] = "20261224_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ai_runs",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("trace_id", sa.String(), nullable=False),
        sa.Column("conversation_id", sa.String(), nullable=False),
        sa.Column("message_id", sa.String(), nullable=False),
        sa.Column("intent", sa.String(), nullable=False),
        sa.Column("additional_intents", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("entities", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("route", sa.String(), nullable=False),
        sa.Column("risk_level", sa.String(), nullable=False),
        sa.Column("required_queries", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("evidence_refs", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("reply_draft", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.String(), server_default="mock-rules-v1", nullable=False),
        sa.Column("model_mode", sa.String(), server_default="mock", nullable=False),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("estimated_cost", sa.Numeric(12, 6), server_default="0", nullable=False),
        sa.Column("duration_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "conversation_id"], ["conversations.batch_id", "conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["batch_id", "message_id"], ["messages.batch_id", "messages.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.UniqueConstraint("batch_id", "message_id", name="uq_ai_runs_batch_message"),
        sa.UniqueConstraint("batch_id", "trace_id", name="uq_ai_runs_batch_trace"),
        sa.CheckConstraint("route IN ('auto', 'clarify', 'review', 'handoff', 'human_only')", name="ck_ai_runs_route"),
        sa.CheckConstraint("state IN ('running', 'waiting_review', 'succeeded', 'failed', 'invalidated')", name="ck_ai_runs_state"),
    )
    op.create_index("ix_ai_runs_batch_state_created", "ai_runs", ["batch_id", "state", "created_at"])

    op.create_table(
        "trace_events",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("node", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("input_summary", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("output_summary", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("duration_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "run_id"], ["ai_runs.batch_id", "ai_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.UniqueConstraint("batch_id", "run_id", "sequence_no", name="uq_trace_event_run_sequence"),
    )
    op.create_index("ix_trace_events_batch_run_sequence", "trace_events", ["batch_id", "run_id", "sequence_no"])


def downgrade() -> None:
    op.drop_index("ix_trace_events_batch_run_sequence", table_name="trace_events")
    op.drop_table("trace_events")
    op.drop_index("ix_ai_runs_batch_state_created", table_name="ai_runs")
    op.drop_table("ai_runs")
