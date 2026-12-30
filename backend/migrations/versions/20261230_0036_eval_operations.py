"""Redacted issue provenance and per-workspace regression schedules."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261230_0036"
down_revision = "20261230_0035"
branch_labels = depends_on = None


def upgrade():
    op.create_table("eval_schedules",
        sa.Column("batch_id", sa.UUID, sa.ForeignKey("demo_batches.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("dataset_id", sa.UUID, sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_id", sa.String, nullable=False), sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("minute", sa.Integer, nullable=False), sa.Column("weekday", sa.Integer),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("last_run", sa.UUID), sa.Column("revision", sa.Integer, nullable=False))
    op.create_table("eval_issues",
        sa.Column("id", sa.UUID, primary_key=True),
        sa.Column("batch_id", sa.UUID, sa.ForeignKey("demo_batches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_id", sa.String, nullable=False), sa.Column("sample", JSONB, nullable=False),
        sa.Column("annotation", JSONB), sa.Column("replay_id", sa.UUID),
        sa.Column("dataset_id", sa.UUID), sa.Column("verified_id", sa.UUID),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("batch_id", "source_id"))


def downgrade():
    op.drop_table("eval_issues")
    op.drop_table("eval_schedules")
