"""Add isolated demo entities and read-model tables.

Revision ID: 20261224_0002
Revises: 20261224_0001
Create Date: 2026-12-24
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261224_0002"
down_revision: Union[str, None] = "20261224_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("demo_batches", sa.Column("configuration", postgresql.JSONB(), server_default="{}", nullable=False))

    op.create_table(
        "customers",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("tier", sa.String(), nullable=False),
        sa.Column("sales_user_id", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.CheckConstraint("tier IN ('key', 'standard', 'new')", name="ck_customers_tier"),
    )
    op.create_index("ix_customers_batch_name", "customers", ["batch_id", "name"])

    op.create_table(
        "contacts",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("customer_id", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
        sa.PrimaryKeyConstraint("batch_id", "id"),
    )
    op.create_table(
        "contact_identities",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("account", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "contact_id"], ["contacts.batch_id", "contacts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_id", "channel", "account", "external_id", name="uq_contact_identity_external"),
    )

    op.create_table(
        "products",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
    )
    op.create_table(
        "inventory_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", sa.String(), nullable=False),
        sa.Column("color_code", sa.String(), nullable=False),
        sa.Column("available_quantity", sa.Numeric(14, 2), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(), server_default="mock-wms", nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "product_id"], ["products.batch_id", "products.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_id", "product_id", "color_code", "updated_at", name="uq_inventory_snapshot_version"),
        sa.CheckConstraint("available_quantity >= 0", name="ck_inventory_available_nonnegative"),
    )
    op.create_index("ix_inventory_batch_product_color_updated", "inventory_snapshots", ["batch_id", "product_id", "color_code", "updated_at"])

    op.create_table(
        "orders",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("customer_id", sa.String(), nullable=False),
        sa.Column("product_id", sa.String(), nullable=False),
        sa.Column("color_code", sa.String(), nullable=False),
        sa.Column("quantity_m", sa.Numeric(14, 2), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("estimated_date", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
        sa.ForeignKeyConstraint(["batch_id", "product_id"], ["products.batch_id", "products.id"]),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.CheckConstraint("quantity_m > 0", name="ck_orders_quantity_positive"),
    )
    op.create_index("ix_orders_batch_customer", "orders", ["batch_id", "customer_id"])

    op.create_table(
        "knowledge_documents",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
    )
    op.create_table(
        "knowledge_versions",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("document_id", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.String(), nullable=True),
        sa.Column("visibility", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "document_id"], ["knowledge_documents.batch_id", "knowledge_documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["batch_id", "product_id"], ["products.batch_id", "products.id"]),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.UniqueConstraint("batch_id", "document_id", "version", name="uq_knowledge_document_version"),
        sa.CheckConstraint("visibility IN ('public', 'internal')", name="ck_knowledge_visibility"),
        sa.CheckConstraint("status IN ('draft', 'published', 'disabled', 'expired')", name="ck_knowledge_status"),
    )
    op.create_index("ix_knowledge_batch_status_visibility", "knowledge_versions", ["batch_id", "status", "visibility"])

    op.create_table(
        "conversations",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("customer_id", sa.String(), nullable=True),
        sa.Column("contact_id", sa.String(), nullable=True),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("channel_account", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="new", nullable=False),
        sa.Column("owner_mode", sa.String(), server_default="ai", nullable=False),
        sa.Column("assignee_id", sa.String(), nullable=True),
        sa.Column("current_message_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
        sa.ForeignKeyConstraint(["batch_id", "contact_id"], ["contacts.batch_id", "contacts.id"]),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.CheckConstraint("status IN ('new', 'ai_processing', 'pending_agent', 'agent_processing', 'waiting_customer', 'closed')", name="ck_conversations_status"),
        sa.CheckConstraint("owner_mode IN ('ai', 'pending_takeover', 'human')", name="ck_conversations_owner_mode"),
    )
    op.create_index("ix_conversations_batch_status_owner_last", "conversations", ["batch_id", "status", "owner_mode", "last_message_at"])

    op.create_table(
        "messages",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("conversation_id", sa.String(), nullable=False),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("channel_account", sa.String(), nullable=False),
        sa.Column("source_message_id", sa.String(), nullable=True),
        sa.Column("direction", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="received", nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("attachment_refs", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "conversation_id"], ["conversations.batch_id", "conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.UniqueConstraint("batch_id", "channel", "channel_account", "source_message_id", name="uq_message_channel_source"),
        sa.CheckConstraint("direction IN ('inbound', 'outbound', 'internal')", name="ck_messages_direction"),
        sa.CheckConstraint("status IN ('received', 'processing', 'sent', 'failed', 'unknown')", name="ck_messages_status"),
    )
    op.create_index("ix_messages_batch_conversation_created", "messages", ["batch_id", "conversation_id", "created_at"])

    op.create_table(
        "tickets",
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("conversation_id", sa.String(), nullable=False),
        sa.Column("message_id", sa.String(), nullable=False),
        sa.Column("customer_id", sa.String(), nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("order_id", sa.String(), nullable=True),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("customer_text", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.String(), nullable=False),
        sa.Column("priority", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("assigned_to", sa.String(), nullable=True),
        sa.Column("sla_due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
        sa.ForeignKeyConstraint(["batch_id", "contact_id"], ["contacts.batch_id", "contacts.id"]),
        sa.ForeignKeyConstraint(["batch_id", "order_id"], ["orders.batch_id", "orders.id"]),
        sa.PrimaryKeyConstraint("batch_id", "id"),
        sa.CheckConstraint("status IN ('pending', 'assigned', 'in_progress', 'awaiting_customer', 'resolved', 'closed')", name="ck_tickets_status"),
        sa.CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name="ck_tickets_priority"),
    )
    op.create_index("ix_tickets_batch_status_created", "tickets", ["batch_id", "status", "created_at"])

    op.create_table(
        "idempotency_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("operation", "key", name="uq_idempotency_operation_key"),
    )


def downgrade() -> None:
    op.drop_table("idempotency_records")
    op.drop_index("ix_tickets_batch_status_created", table_name="tickets")
    op.drop_table("tickets")
    op.drop_index("ix_messages_batch_conversation_created", table_name="messages")
    op.drop_table("messages")
    op.drop_index("ix_conversations_batch_status_owner_last", table_name="conversations")
    op.drop_table("conversations")
    op.drop_index("ix_knowledge_batch_status_visibility", table_name="knowledge_versions")
    op.drop_table("knowledge_versions")
    op.drop_table("knowledge_documents")
    op.drop_index("ix_orders_batch_customer", table_name="orders")
    op.drop_table("orders")
    op.drop_index("ix_inventory_batch_product_color_updated", table_name="inventory_snapshots")
    op.drop_table("inventory_snapshots")
    op.drop_table("products")
    op.drop_table("contact_identities")
    op.drop_table("contacts")
    op.drop_index("ix_customers_batch_name", table_name="customers")
    op.drop_table("customers")
    op.drop_column("demo_batches", "configuration")
