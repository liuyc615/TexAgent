"""Add denormalized evidence references to messages."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261227_0023"
down_revision = "20261227_0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column(
        "evidence_refs", postgresql.JSONB(astext_type=sa.Text()),
        server_default="[]", nullable=False,
    ))


def downgrade() -> None:
    op.drop_column("messages", "evidence_refs")
