"""Batch-scoped model profiles, isolated from policy snapshots."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "20261228_0033"
down_revision = "20261228_0032"
branch_labels = depends_on = None


def upgrade():
    op.create_table("model_libraries",
        sa.Column("batch_id", sa.UUID(), sa.ForeignKey("demo_batches.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("profiles", JSONB(), nullable=False))


def downgrade():
    op.drop_table("model_libraries")
