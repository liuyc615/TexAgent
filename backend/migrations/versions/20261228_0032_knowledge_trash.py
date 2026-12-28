"""Store deletion metadata and the previously active knowledge version."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261228_0032"
down_revision = "20261228_0031"
branch_labels = depends_on = None


def upgrade():
    op.add_column("knowledge_documents", sa.Column("trash", JSONB(), nullable=True))


def downgrade():
    op.execute("""
        UPDATE knowledge_versions v SET status = 'published'
        FROM knowledge_documents d WHERE d.batch_id = v.batch_id AND d.id = v.document_id
          AND d.trash->>'published_id' = v.id AND v.status = 'disabled'
    """)
    op.drop_column("knowledge_documents", "trash")
