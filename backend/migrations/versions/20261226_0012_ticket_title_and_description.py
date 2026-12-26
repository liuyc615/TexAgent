"""Store confirmed ticket titles and review descriptions separately."""

from alembic import op
import sqlalchemy as sa

revision = "20261226_0012"
down_revision = "20261225_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tickets", sa.Column("title", sa.String(), nullable=True))
    op.add_column("tickets", sa.Column("description", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("tickets", "description")
    op.drop_column("tickets", "title")
