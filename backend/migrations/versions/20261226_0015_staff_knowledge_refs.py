"""Keep internal knowledge references separate from customer facing evidence."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261226_0015"
down_revision = "20261226_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("staff_evidence_refs", JSONB(), nullable=False, server_default="[]"))


def downgrade() -> None:
    op.drop_column("ai_runs", "staff_evidence_refs")
