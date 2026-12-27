"""Store customer-reported satisfaction after conversation closure."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261227_0020"
down_revision = "20261227_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_feedback",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", sa.String(), nullable=False),
        sa.Column("customer_id", sa.String(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("customer_quote", sa.Text(), nullable=False),
        sa.Column("recorded_by", sa.String(), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("rating BETWEEN 1 AND 5", name="ck_customer_feedback_rating"),
        sa.ForeignKeyConstraint(["batch_id", "conversation_id"], ["conversations.batch_id", "conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "conversation_id"),
    )
    op.create_index("ix_customer_feedback_batch_rating_created", "customer_feedback", ["batch_id", "rating", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_customer_feedback_batch_rating_created", table_name="customer_feedback")
    op.drop_table("customer_feedback")
