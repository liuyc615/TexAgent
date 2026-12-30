"""Workspace-scoped evaluation datasets, runs and case results."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261230_0035"
down_revision = "20261229_0034"
branch_labels = depends_on = None


def upgrade():
    def workspace():
        return sa.Column("batch_id", sa.UUID, sa.ForeignKey("demo_batches.id", ondelete="CASCADE"), nullable=False)

    def timestamp(name="created_at"):
        return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())

    op.create_table("eval_datasets", sa.Column("id", sa.UUID, primary_key=True), workspace(),
                    sa.Column("name", sa.String, nullable=False), sa.Column("digest", sa.String, nullable=False),
                    sa.Column("cases", JSONB, nullable=False), timestamp(), sa.UniqueConstraint("batch_id", "digest"))
    op.create_table("eval_runs", sa.Column("id", sa.UUID, primary_key=True), workspace(),
                    sa.Column("dataset_id", sa.UUID, sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False),
                    sa.Column("parent_id", sa.UUID), sa.Column("baseline_id", sa.UUID),
                    sa.Column("baseline", sa.Boolean, nullable=False), sa.Column("scope", sa.String, nullable=False),
                    sa.Column("status", sa.String, nullable=False), sa.Column("snapshot", JSONB, nullable=False),
                    sa.Column("case_ids", JSONB, nullable=False), sa.Column("summary", JSONB, nullable=False),
                    sa.Column("lease", sa.UUID), timestamp("updated_at"), timestamp())
    op.create_index("ix_eval_history", "eval_runs", ["batch_id", "created_at"])
    op.create_index("uq_eval_active", "eval_runs", ["batch_id"], unique=True,
                    postgresql_where=sa.text("status IN ('queued','running','cancelling')"))
    op.create_index("uq_eval_baseline", "eval_runs", ["dataset_id"], unique=True, postgresql_where=sa.text("baseline"))
    op.create_table("eval_results",
                    sa.Column("run_id", sa.UUID, sa.ForeignKey("eval_runs.id", ondelete="CASCADE"), primary_key=True),
                    sa.Column("case_id", sa.String, primary_key=True), sa.Column("result", JSONB, nullable=False))


def downgrade():
    op.drop_table("eval_results")
    op.drop_table("eval_runs")
    op.drop_table("eval_datasets")
