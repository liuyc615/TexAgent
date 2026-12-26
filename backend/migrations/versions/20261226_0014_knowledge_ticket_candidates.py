"""Track knowledge candidates created from resolved tickets."""

from alembic import op
import sqlalchemy as sa


revision = "20261226_0014"
down_revision = "20261226_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("knowledge_versions", sa.Column("category", sa.String(), nullable=True))
    op.add_column("knowledge_versions", sa.Column("source_type", sa.String(), nullable=True))
    op.add_column("knowledge_versions", sa.Column("source_ticket_id", sa.String(), nullable=True))
    op.create_foreign_key("fk_candidate_ticket", "knowledge_versions", "tickets", ["batch_id","source_ticket_id"], ["batch_id","id"])
    op.create_index("ix_knowledge_versions_source_ticket", "knowledge_versions", ["batch_id", "source_ticket_id"])


def downgrade() -> None:
    op.drop_constraint("fk_candidate_ticket", "knowledge_versions", type_="foreignkey")
    op.drop_index("ix_knowledge_versions_source_ticket", table_name="knowledge_versions")
    op.drop_column("knowledge_versions", "source_ticket_id")
    op.drop_column("knowledge_versions", "source_type")
    op.drop_column("knowledge_versions", "category")
