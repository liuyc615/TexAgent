"""Add versioned customer service tags and follow-up history."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261226_0018"
down_revision = "20261226_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("customers", sa.Column("service_tags", postgresql.JSONB(), server_default="[]", nullable=False))
    op.add_column("customers", sa.Column("row_version", sa.Integer(), server_default="1", nullable=False))
    op.create_table(
        "customer_followups",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("customer_id", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), nullable=False),
        sa.Column("actor_role", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
    )
    op.create_index("ix_customer_followups_batch_customer_created", "customer_followups", ["batch_id", "customer_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_customer_followups_batch_customer_created", table_name="customer_followups")
    op.drop_table("customer_followups")
    op.drop_column("customers", "row_version")
    op.drop_column("customers", "service_tags")
