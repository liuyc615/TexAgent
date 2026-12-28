"""Scope historical document activity to the workspace and use the original actor."""
from alembic import op

revision = "20261228_0031"
down_revision = "20261228_0030"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        UPDATE knowledge_documents d
        SET created_by = COALESCE((
                SELECT actor_id FROM audit_logs a WHERE a.batch_id = d.batch_id
                AND a.resource_type = 'knowledge' AND a.resource_id = v.id
                AND a.action_type IN ('knowledge_draft_created','knowledge_created','knowledge_candidate_created')
                ORDER BY a.created_at LIMIT 1
            ), i.created_by, d.created_by),
            updated_at = greatest(d.created_at, (
                SELECT max(a.created_at) FROM audit_logs a
                WHERE a.batch_id = d.batch_id AND a.resource_type = 'knowledge'
                AND split_part(a.resource_id, '@', 1) = d.id
            ), (
                SELECT max(f.created_at) FROM knowledge_versions k
                JOIN knowledge_imports f ON f.batch_id=k.batch_id AND f.id=k.source_import_id
                WHERE k.batch_id=d.batch_id AND k.document_id=d.id
            ))
        FROM knowledge_versions v
        LEFT JOIN knowledge_imports i ON i.batch_id=v.batch_id AND i.id=v.source_import_id
        WHERE v.batch_id=d.batch_id AND v.document_id=d.id AND v.version=1
    """)


def downgrade():
    # The former timestamps may include another workspace's activity.
    pass
