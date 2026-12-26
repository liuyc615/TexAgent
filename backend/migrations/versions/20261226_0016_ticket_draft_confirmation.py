"""Bind confirmed ticket drafts to their single created ticket."""

from alembic import op
import sqlalchemy as sa

revision = "20261226_0016"
down_revision = "20261226_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ticket_drafts", sa.Column("confirmed_ticket_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "fk_ticket_drafts_confirmed_ticket", "ticket_drafts", "tickets",
        ["batch_id", "confirmed_ticket_id"], ["batch_id", "id"],
    )


def downgrade() -> None:
    op.drop_constraint("fk_ticket_drafts_confirmed_ticket", "ticket_drafts", type_="foreignkey")
    op.drop_column("ticket_drafts", "confirmed_ticket_id")
