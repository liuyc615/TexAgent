"""Add batch-scoped ticket attachment storage."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261227_0019"
down_revision = "20261226_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ticket_attachments",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("ticket_id", sa.String(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("uploaded_by", sa.String(), nullable=False),
        sa.Column("action_id", sa.String(length=100), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "ticket_id"], ["tickets.batch_id", "tickets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.UniqueConstraint("batch_id", "uploaded_by", "action_id", name="uq_ticket_attachment_action"),
    )
    op.create_index("ix_ticket_attachments_batch_ticket_created", "ticket_attachments", ["batch_id", "ticket_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_ticket_attachments_batch_ticket_created", table_name="ticket_attachments")
    op.drop_table("ticket_attachments")
