"""Add visible catalog metadata to knowledge documents.

Revision ID: 20261228_0030
Revises: 20261228_0029
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261228_0030"
down_revision = "20261228_0029"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("knowledge_documents", sa.Column("created_by", sa.String(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("tags", postgresql.JSONB(), server_default="[]", nullable=False))
    op.add_column("knowledge_documents", sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.execute("""
        UPDATE knowledge_documents d
        SET created_by = (SELECT v.owner_id FROM knowledge_versions v
                          WHERE v.batch_id = d.batch_id AND v.document_id = d.id
                          ORDER BY v.version LIMIT 1),
            tags = CASE WHEN (SELECT v.source_type FROM knowledge_versions v
                              WHERE v.batch_id = d.batch_id AND v.document_id = d.id
                              ORDER BY v.version LIMIT 1) = 'file' THEN '[\"文件导入\"]'::jsonb
                        WHEN (SELECT v.source_type FROM knowledge_versions v
                              WHERE v.batch_id = d.batch_id AND v.document_id = d.id
                              ORDER BY v.version LIMIT 1) = 'ticket' THEN '[\"工单经验\"]'::jsonb
                        ELSE '[]'::jsonb END,
            updated_at = COALESCE((SELECT max(a.created_at) FROM audit_logs a
                                   WHERE a.batch_id = d.batch_id AND a.resource_type = 'knowledge'
                                     AND split_part(a.resource_id, '@', 1) = d.id), d.created_at)
    """)


def downgrade():
    op.drop_column("knowledge_documents", "updated_at")
    op.drop_column("knowledge_documents", "tags")
    op.drop_column("knowledge_documents", "created_by")
