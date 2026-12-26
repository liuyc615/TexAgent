"""Persist reply draft versions for review and final-send audit."""

from alembic import op
import sqlalchemy as sa

revision = "20261226_0017"
down_revision = "20261226_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("reply_draft_version", sa.Integer(), server_default="1", nullable=False))


def downgrade() -> None:
    op.drop_column("ai_runs", "reply_draft_version")
