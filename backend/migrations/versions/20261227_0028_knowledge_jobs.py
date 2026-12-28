"""Add asynchronous knowledge processing jobs.
Revision ID: 20261227_0028
Revises: 20261227_0027
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261227_0028"
down_revision = "20261227_0027"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table(
        "knowledge_jobs",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("document_id", sa.String(), nullable=True),
        sa.Column("version_id", sa.String(), nullable=True),
        sa.Column("job_type", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="queued"),
        sa.Column("total_items", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completed_items", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_items", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["batch_id", "document_id"], ["knowledge_documents.batch_id", "knowledge_documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["batch_id", "version_id"], ["knowledge_versions.batch_id", "knowledge_versions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
    )
    op.create_index("ix_knowledge_jobs_batch_created", "knowledge_jobs", ["batch_id", "created_at"])
    op.create_index("ix_knowledge_jobs_status", "knowledge_jobs", ["status"])
    op.create_table(
        "knowledge_job_items",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("chunk_id", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="queued"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["batch_id", "job_id"], ["knowledge_jobs.batch_id", "knowledge_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["batch_id", "chunk_id"], ["knowledge_chunks.batch_id", "knowledge_chunks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.UniqueConstraint("batch_id", "job_id", "chunk_id", name="uq_knowledge_job_chunk"),
    )
    op.create_index("ix_knowledge_job_items_status", "knowledge_job_items", ["job_id", "status"])

def downgrade():
    op.drop_index("ix_knowledge_job_items_status", table_name="knowledge_job_items")
    op.drop_table("knowledge_job_items")
    op.drop_index("ix_knowledge_jobs_status", table_name="knowledge_jobs")
    op.drop_index("ix_knowledge_jobs_batch_created", table_name="knowledge_jobs")
    op.drop_table("knowledge_jobs")
