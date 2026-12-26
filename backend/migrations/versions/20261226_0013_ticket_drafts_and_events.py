"""Persist ticket draft versions and ticket event history."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261226_0013"
down_revision = "20261226_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ticket_drafts",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("conversation_id", sa.String(), nullable=False),
        sa.Column("message_id", sa.String(), nullable=False),
        sa.Column("customer_id", sa.String(), nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("order_id", sa.String(), nullable=True),
        sa.Column("status", sa.String(), server_default="draft", nullable=False),
        sa.Column("current_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('draft', 'confirmed', 'cancelled')", name="ck_ticket_drafts_status"),
        sa.ForeignKeyConstraint(["batch_id", "conversation_id"], ["conversations.batch_id", "conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
        sa.ForeignKeyConstraint(["batch_id", "contact_id"], ["contacts.batch_id", "contacts.id"]),
        sa.ForeignKeyConstraint(["batch_id", "order_id"], ["orders.batch_id", "orders.id"]),
        sa.PrimaryKeyConstraint("batch_id", "id"),
    )
    op.create_index("ix_ticket_drafts_batch_conversation_status", "ticket_drafts", ["batch_id", "conversation_id", "status"])

    op.create_table(
        "ticket_draft_versions",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("draft_id", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("category", sa.String(), server_default="other", nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(), nullable=False),
        sa.Column("order_id", sa.String(), nullable=True),
        sa.Column("evidence_refs", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("conversation_version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name="ck_ticket_draft_versions_priority"),
        sa.ForeignKeyConstraint(["batch_id", "draft_id"], ["ticket_drafts.batch_id", "ticket_drafts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.UniqueConstraint("batch_id", "draft_id", "version", name="uq_ticket_draft_version"),
    )

    op.create_table(
        "ticket_events",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("ticket_id", sa.String(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("from_status", sa.String(), nullable=True),
        sa.Column("to_status", sa.String(), nullable=True),
        sa.Column("actor_id", sa.String(), nullable=False),
        sa.Column("actor_role", sa.String(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("evidence_refs", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "ticket_id"], ["tickets.batch_id", "tickets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.UniqueConstraint("batch_id", "ticket_id", "sequence_no", name="uq_ticket_event_sequence"),
    )
    op.create_index("ix_ticket_events_batch_ticket_created", "ticket_events", ["batch_id", "ticket_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_ticket_events_batch_ticket_created", table_name="ticket_events")
    op.drop_table("ticket_events")
    op.drop_table("ticket_draft_versions")
    op.drop_index("ix_ticket_drafts_batch_conversation_status", table_name="ticket_drafts")
    op.drop_table("ticket_drafts")
