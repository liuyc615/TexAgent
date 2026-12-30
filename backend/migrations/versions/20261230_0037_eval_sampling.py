"""Explicit opt-in for scheduled redacted issue sampling."""
import sqlalchemy as sa
from alembic import op

revision = "20261230_0037"
down_revision = "20261230_0036"
branch_labels = depends_on = None


def upgrade():
    op.add_column("eval_schedules", sa.Column("sample_limit", sa.Integer, nullable=False, server_default="0"))
    op.add_column("eval_schedules", sa.Column("sample_category", sa.String, nullable=False, server_default="review"))
    op.add_column("eval_schedules", sa.Column("account_id", sa.UUID))


def downgrade():
    for name in ("account_id", "sample_category", "sample_limit"):
        op.drop_column("eval_schedules", name)
