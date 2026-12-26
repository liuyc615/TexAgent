"""Store new AI cost estimates in CNY without reinterpreting historical USD.

Revision ID: 20261225_0007
Revises: 20261224_0006
"""

import sqlalchemy as sa
from alembic import op

revision = "20261225_0007"
down_revision = "20261224_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_runs", sa.Column("estimated_cost_cny", sa.Numeric(18, 12), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_runs", "estimated_cost_cny")
