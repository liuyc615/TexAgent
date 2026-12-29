"""Conversation identity, short-term state and delivery dependencies."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from alembic import op

revision = "20261229_0034"
down_revision = "20261228_0033"
branch_labels = depends_on = None


def upgrade():
    op.add_column("conversations", sa.Column("contact_identity_id", PGUUID(as_uuid=True)))
    op.add_column("conversations", sa.Column("conversation_context", JSONB, nullable=False, server_default="{}"))
    op.add_column("conversations", sa.Column("context_version", sa.Integer, nullable=False, server_default="0"))
    op.add_column("conversations", sa.Column("last_channel_seq", sa.BigInteger))
    op.add_column("conversations", sa.Column("context_after_seq", sa.Integer, nullable=False, server_default="0"))
    op.add_column("messages", sa.Column("inbound_seq", sa.Integer))
    op.add_column("messages", sa.Column("channel_seq", sa.BigInteger))
    op.add_column("messages", sa.Column("delivery_context", JSONB, nullable=False, server_default="{}"))
    op.add_column("messages", sa.Column("ingested_at", sa.DateTime(timezone=True)))
    op.add_column("ai_runs", sa.Column("context_ref", JSONB, nullable=False, server_default="{}"))
    op.add_column("ai_runs", sa.Column("lease_until", sa.DateTime(timezone=True)))
    op.add_column("ai_runs", sa.Column("execution_token", sa.String))
    op.add_column("ai_runs", sa.Column("attempt_count", sa.Integer, nullable=False, server_default="0"))
    op.create_unique_constraint("uq_identity_batch_id", "contact_identities", ["batch_id", "id"])
    op.create_foreign_key("fk_conversation_identity", "conversations", "contact_identities",
                          ["batch_id", "contact_identity_id"], ["batch_id", "id"])
    op.create_unique_constraint("uq_message_inbound_seq", "messages", ["batch_id", "conversation_id", "inbound_seq"])
    op.execute("""
        UPDATE conversations c SET contact_identity_id = i.identity_id
        FROM (SELECT batch_id, contact_id, channel, account, (array_agg(id))[1] AS identity_id
              FROM contact_identities GROUP BY batch_id, contact_id, channel, account HAVING count(*) = 1) i
        WHERE (c.batch_id,c.contact_id,c.channel,c.channel_account) = (i.batch_id,i.contact_id,i.channel,i.account)
    """)


def downgrade():
    op.drop_constraint("uq_message_inbound_seq", "messages")
    op.drop_constraint("fk_conversation_identity", "conversations")
    op.drop_constraint("uq_identity_batch_id", "contact_identities")
    op.drop_column("ai_runs", "attempt_count")
    op.drop_column("ai_runs", "execution_token")
    op.drop_column("ai_runs", "lease_until")
    op.drop_column("ai_runs", "context_ref")
    op.drop_column("messages", "ingested_at")
    op.drop_column("messages", "delivery_context")
    op.drop_column("messages", "channel_seq")
    op.drop_column("messages", "inbound_seq")
    op.drop_column("conversations", "context_after_seq")
    op.drop_column("conversations", "last_channel_seq")
    op.drop_column("conversations", "context_version")
    op.drop_column("conversations", "conversation_context")
    op.drop_column("conversations", "contact_identity_id")
