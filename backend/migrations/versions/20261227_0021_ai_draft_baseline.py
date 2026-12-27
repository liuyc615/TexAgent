"""Store the original AI reply draft for review effectiveness metrics."""

from alembic import op
import sqlalchemy as sa

revision = "20261227_0021"
down_revision = "20261227_0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("original_reply_draft", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_runs", "original_reply_draft")
