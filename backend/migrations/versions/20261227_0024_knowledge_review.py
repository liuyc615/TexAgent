"""knowledge_review

Revision ID: 20261227_0024
Revises: 20261227_0023
Create Date: 2026-12-27 10:23:11.509297
"""
from collections.abc import Sequence
from typing import Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '20261227_0024'
down_revision: Union[str, None] = '20261227_0023'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('knowledge_documents', sa.Column('row_version', sa.Integer(), server_default='1', nullable=False))
    op.add_column('knowledge_versions', sa.Column('title_snapshot', sa.Text(), nullable=True))
    op.add_column('knowledge_versions', sa.Column('owner_id', sa.String(), nullable=True))
    op.add_column('knowledge_versions', sa.Column('color_code', sa.String(), nullable=True))
    op.add_column('knowledge_versions', sa.Column('trust_level', sa.String(), server_default='guidance', nullable=False))
    op.add_column('knowledge_versions', sa.Column('allowed_roles', postgresql.JSONB(astext_type=sa.Text()), server_default='["agent","manager"]', nullable=False))
    op.add_column('knowledge_versions', sa.Column('facts', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False))
    op.add_column('knowledge_versions', sa.Column('source_import_id', sa.String(), nullable=True))
    op.add_column('knowledge_versions', sa.Column('source_group', sa.String(), nullable=True))
    op.add_column('knowledge_versions', sa.Column('index_state', sa.String(), server_default='pending', nullable=False))
    op.add_column('knowledge_versions', sa.Column('index_profile', sa.String(), nullable=True))
    op.add_column('knowledge_versions', sa.Column('prepared_hash', sa.String(length=64), nullable=True))
    op.add_column('knowledge_versions', sa.Column('published_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('knowledge_versions', sa.Column('published_by', sa.String(), nullable=True))
    op.execute("""
        UPDATE knowledge_versions AS v SET title_snapshot = d.title,
            source_type = coalesce(v.source_type, 'template'),
            index_state = CASE WHEN v.status = 'published' THEN 'ready' ELSE 'pending' END
        FROM knowledge_documents AS d WHERE d.batch_id = v.batch_id AND d.id = v.document_id
    """)
    op.execute("""
        UPDATE knowledge_versions AS v SET source_type = 'file', source_import_id = c.import_id,
            color_code = c.color_code FROM knowledge_chunks AS c
        WHERE c.batch_id = v.batch_id AND c.version_id = v.id AND c.ordinal = 0
    """)
    op.create_check_constraint("ck_kv_content", "knowledge_versions",
        "version > 0 AND (valid_to IS NULL OR valid_from <= valid_to) AND length(btrim(body)) > 0")
    op.create_index('uq_kv_one_published', 'knowledge_versions', ['batch_id', 'document_id'], unique=True, postgresql_where=sa.text("status = 'published'"))
    op.create_foreign_key('fk_knowledge_import', 'knowledge_versions', 'knowledge_imports', ['batch_id', 'source_import_id'], ['batch_id', 'id'])
    op.create_foreign_key('fk_knowledge_owner', 'knowledge_versions', 'users', ['batch_id', 'owner_id'], ['batch_id', 'id'])


def downgrade() -> None:
    op.drop_constraint("ck_kv_content", "knowledge_versions", type_="check")
    op.drop_constraint('fk_knowledge_owner', 'knowledge_versions', type_='foreignkey')
    op.drop_constraint('fk_knowledge_import', 'knowledge_versions', type_='foreignkey')
    op.drop_index('uq_kv_one_published', table_name='knowledge_versions', postgresql_where=sa.text("status = 'published'"))
    op.drop_column('knowledge_versions', 'published_by')
    op.drop_column('knowledge_versions', 'published_at')
    op.drop_column('knowledge_versions', 'prepared_hash')
    op.drop_column('knowledge_versions', 'index_profile')
    op.drop_column('knowledge_versions', 'index_state')
    op.drop_column('knowledge_versions', 'source_group')
    op.drop_column('knowledge_versions', 'source_import_id')
    op.drop_column('knowledge_versions', 'facts')
    op.drop_column('knowledge_versions', 'allowed_roles')
    op.drop_column('knowledge_versions', 'trust_level')
    op.drop_column('knowledge_versions', 'color_code')
    op.drop_column('knowledge_versions', 'owner_id')
    op.drop_column('knowledge_versions', 'title_snapshot')
    op.drop_column('knowledge_documents', 'row_version')
