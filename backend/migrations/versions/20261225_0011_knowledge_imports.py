"""Store batch-scoped source documents and immutable imported passages."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from pgvector.sqlalchemy import Vector

revision = "20261225_0011"
down_revision = "20261225_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_imports",
        sa.Column("batch_id", sa.UUID(), primary_key=True),
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("action_id", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("original_name", sa.String(), nullable=False),
        sa.Column("original", sa.LargeBinary(), nullable=False),
        sa.Column("file_sha256", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("preview_hash", sa.String(64), nullable=False),
        sa.Column("manifest", JSONB(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("confirmation", JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("batch_id", "created_by", "action_id", name="uq_import_action"),
    )
    op.create_index("ix_import_hash", "knowledge_imports", ["batch_id", "file_sha256"])
    op.create_table(
        "knowledge_chunks",
        sa.Column("batch_id", sa.UUID(), primary_key=True),
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("version_id", sa.String(), nullable=False),
        sa.Column("import_id", sa.String(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("section_path", sa.Text(), nullable=False),
        sa.Column("color_code", sa.String()),
        sa.Column("start_char", sa.Integer(), nullable=False),
        sa.Column("end_char", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("source_spans", JSONB(), nullable=False),
        sa.Column("embedding", Vector(512)),
        sa.Column("embedding_model", sa.String()),
        sa.ForeignKeyConstraint(["batch_id", "version_id"], ["knowledge_versions.batch_id",
                                "knowledge_versions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["batch_id", "import_id"], ["knowledge_imports.batch_id",
                                "knowledge_imports.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("batch_id", "version_id", "ordinal", name="uq_chunk_ordinal"),
        sa.CheckConstraint("ordinal >= 0 AND start_char >= 0 AND end_char > start_char", name="ck_chunk_span"),
    )


def downgrade() -> None:
    op.drop_table("knowledge_chunks")
    op.drop_table("knowledge_imports")
