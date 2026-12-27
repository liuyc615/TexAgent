"""knowledge citations

Revision ID: 20261227_0022
Revises: 20261227_0021
Create Date: 2026-12-27 10:06:12.279829
"""
from collections.abc import Sequence
from typing import Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '20261227_0022'
down_revision: Union[str, None] = '20261227_0021'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('knowledge_citations',
    sa.Column('batch_id', sa.UUID(), nullable=False),
    sa.Column('id', sa.String(), nullable=False),
    sa.Column('run_id', sa.String(), nullable=True),
    sa.Column('source_message_id', sa.String(), nullable=False),
    sa.Column('version_id', sa.String(), nullable=False),
    sa.Column('chunk_id', sa.String(), nullable=True),
    sa.Column('reference', sa.String(), nullable=False),
    sa.Column('purpose', sa.String(), nullable=False),
    sa.Column('rank', sa.Integer(), nullable=True),
    sa.Column('lexical_score', sa.Float(), nullable=True),
    sa.Column('cosine_score', sa.Float(), nullable=True),
    sa.Column('rrf_rank', sa.Integer(), nullable=True),
    sa.Column('rrf_score', sa.Float(), nullable=True),
    sa.Column('rerank_score', sa.Float(), nullable=True),
    sa.Column('prompt_included', sa.Boolean(), nullable=False),
    sa.Column('draft_used', sa.Boolean(), nullable=False),
    sa.Column('quote_snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('field_names', postgresql.JSONB(astext_type=sa.Text()), server_default='[]', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("purpose = 'customer' OR (purpose = 'staff' AND NOT prompt_included AND NOT draft_used)", name='ck_citation_usage'),
    sa.ForeignKeyConstraint(['batch_id', 'chunk_id'], ['knowledge_chunks.batch_id', 'knowledge_chunks.id'], ),
    sa.ForeignKeyConstraint(['batch_id', 'run_id'], ['ai_runs.batch_id', 'ai_runs.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['batch_id', 'source_message_id'], ['messages.batch_id', 'messages.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['batch_id', 'version_id'], ['knowledge_versions.batch_id', 'knowledge_versions.id'], ),
    sa.PrimaryKeyConstraint('batch_id', 'id'),
    sa.UniqueConstraint('batch_id', 'run_id', 'purpose', 'reference', name='uq_run_reference')
    )
    op.create_index('ix_citation_source', 'knowledge_citations', ['batch_id', 'source_message_id'], unique=False)
    op.create_index('ix_citation_version', 'knowledge_citations', ['batch_id', 'version_id', 'created_at'], unique=False)
    op.create_table('message_knowledge_refs',
    sa.Column('batch_id', sa.UUID(), nullable=False),
    sa.Column('outbound_message_id', sa.String(), nullable=False),
    sa.Column('citation_id', sa.String(), nullable=False),
    sa.Column('confirmed_by', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['batch_id', 'citation_id'], ['knowledge_citations.batch_id', 'knowledge_citations.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['batch_id', 'outbound_message_id'], ['messages.batch_id', 'messages.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('batch_id', 'outbound_message_id', 'citation_id')
    )
    op.create_index('ix_message_citation', 'message_knowledge_refs', ['batch_id', 'citation_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_message_citation', table_name='message_knowledge_refs')
    op.drop_table('message_knowledge_refs')
    op.drop_index('ix_citation_version', table_name='knowledge_citations')
    op.drop_index('ix_citation_source', table_name='knowledge_citations')
    op.drop_table('knowledge_citations')
