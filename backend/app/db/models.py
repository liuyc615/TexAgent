from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column
from pgvector.sqlalchemy import Vector

from app.core.timezone import TIME_ZONE, parse_time, shanghai_time
from app.db.base import Base


class DemoBatch(Base):
    __tablename__ = "demo_batches"
    __table_args__ = (
        CheckConstraint("mode IN ('mock', 'live')", name="ck_demo_batches_mode"),
        CheckConstraint("purpose IN ('demo', 'evaluation', 'preview')", name="ck_demo_batches_purpose"),
        CheckConstraint("status IN ('active', 'frozen', 'archived')", name="ck_demo_batches_status"),
        Index("ix_demo_batches_purpose_status_created_at", "purpose", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    template_id: Mapped[str] = mapped_column(String, nullable=False)
    mode: Mapped[str] = mapped_column(String, nullable=False, server_default="mock")
    purpose: Mapped[str] = mapped_column(String, nullable=False, server_default="demo")
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    initial_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    timezone: Mapped[str] = mapped_column(String, nullable=False, server_default=TIME_ZONE)
    status: Mapped[str] = mapped_column(String, nullable=False, server_default="active")
    created_by: Mapped[str] = mapped_column(String, nullable=False, server_default="system")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    configuration: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, server_default="{}")


    @property
    def clock_now(self):
        value = (self.configuration or {}).get("clock_now")
        return parse_time(value) if value else shanghai_time(self.initial_time)

    @property
    def policy(self):
        # Normalize legacy workspaces on read, including restored backups.
        workspace = dict((self.configuration or {}).get("workspace", {}))
        for key in ("shadow_v2", "planning_enabled", "freeze_conditions"):
            workspace.pop(key, None)
        return {"normal_hours": 24, "high_hours": 4, "auto_paused": False,
                "suggest_only": False, "auto_intents": ["stock", "spec", "greeting", "order"],
                "receipt_mode": "success", "intent_confidence": 0.8, "context_ttl_minutes": 30,
                "query_rewrite_enabled": True,
                "stock_max_age_minutes": (self.configuration or {}).get("policy", {}).get("stock_max_age_minutes", 30),
                "version": 1, **workspace, "workflow_version": "v2"}


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        ForeignKeyConstraint(
            ["batch_id"],
            ["demo_batches.id"],
            name="fk_users_batch_id_demo_batches",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "role IN ('agent', 'manager', 'quality', 'sales', 'planner')", name="ck_users_role"
        ),
        Index("ix_users_batch_role_active", "batch_id", "role", "active"),
    )

    batch_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, nullable=False
    )
    id: Mapped[str] = mapped_column(String, primary_key=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(String, nullable=False)
    system_access: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[UUID] = mapped_column(PGUUID, primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    # Demo identities have no password and can only use the local demo endpoint.
    password_hash: Mapped[str | None] = mapped_column(String)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failures: Mapped[int] = mapped_column(Integer, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Membership(Base):
    __tablename__ = "account_memberships"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "user_id"], ["users.batch_id", "users.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "user_id"),
    )

    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True)
    batch_id: Mapped[UUID] = mapped_column(PGUUID, primary_key=True)
    user_id: Mapped[str] = mapped_column(String)


class LoginSession(Base):
    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), index=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        CheckConstraint("tier IN ('key', 'standard', 'new')", name="ck_customers_tier"),
        Index("ix_customers_batch_name", "batch_id", "name"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    tier: Mapped[str] = mapped_column(String, nullable=False)
    sales_user_id: Mapped[str | None] = mapped_column(String)
    service_tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")


class CustomerFollowup(Base):
    __tablename__ = "customer_followups"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"], ondelete="CASCADE"),
        Index("ix_customer_followups_batch_customer_created", "batch_id", "customer_id", "created_at"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    customer_id: Mapped[str] = mapped_column(String, nullable=False)
    actor_id: Mapped[str] = mapped_column(String, nullable=False)
    actor_role: Mapped[str] = mapped_column(String, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CustomerFeedback(Base):
    __tablename__ = "customer_feedback"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "conversation_id"], ["conversations.batch_id", "conversations.id"], ondelete="CASCADE"),
        CheckConstraint("rating BETWEEN 1 AND 5", name="ck_customer_feedback_rating"),
        Index("ix_customer_feedback_batch_rating_created", "batch_id", "rating", "created_at"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String, primary_key=True)
    customer_id: Mapped[str] = mapped_column(String, nullable=False)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    customer_quote: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_by: Mapped[str] = mapped_column(String, nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Contact(Base):
    __tablename__ = "contacts"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    customer_id: Mapped[str] = mapped_column(String, nullable=False)
    display_name: Mapped[str] = mapped_column(String, nullable=False)


class ContactIdentity(Base):
    __tablename__ = "contact_identities"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "contact_id"], ["contacts.batch_id", "contacts.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "id", name="uq_identity_batch_id"),
        UniqueConstraint("batch_id", "channel", "account", "external_id", name="uq_contact_identity_external"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    contact_id: Mapped[str] = mapped_column(String, nullable=False)
    channel: Mapped[str] = mapped_column(String, nullable=False)
    account: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str] = mapped_column(String, nullable=False)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),)

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)


class InventorySnapshot(Base):
    __tablename__ = "inventory_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "product_id"], ["products.batch_id", "products.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "product_id", "color_code", "updated_at", name="uq_inventory_snapshot_version"),
        CheckConstraint("available_quantity >= 0", name="ck_inventory_available_nonnegative"),
        Index("ix_inventory_batch_product_color_updated", "batch_id", "product_id", "color_code", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    product_id: Mapped[str] = mapped_column(String, nullable=False)
    color_code: Mapped[str] = mapped_column(String, nullable=False)
    available_quantity: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String, nullable=False, server_default="mock-wms")


class CustomerOrder(Base):
    __tablename__ = "orders"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
        ForeignKeyConstraint(["batch_id", "product_id"], ["products.batch_id", "products.id"]),
        CheckConstraint("quantity_m > 0", name="ck_orders_quantity_positive"),
        Index("ix_orders_batch_customer", "batch_id", "customer_id"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    customer_id: Mapped[str] = mapped_column(String, nullable=False)
    product_id: Mapped[str] = mapped_column(String, nullable=False)
    color_code: Mapped[str] = mapped_column(String, nullable=False)
    quantity_m: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    stage: Mapped[str] = mapped_column(String, nullable=False)
    estimated_date: Mapped[date | None] = mapped_column(Date)


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),)

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    title: Mapped[str] = mapped_column(String, nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_by: Mapped[str | None] = mapped_column(String)
    trash: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class KnowledgeVersion(Base):
    __tablename__ = "knowledge_versions"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "document_id"], ["knowledge_documents.batch_id", "knowledge_documents.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "product_id"], ["products.batch_id", "products.id"]),
        UniqueConstraint("batch_id", "document_id", "version", name="uq_knowledge_document_version"),
        CheckConstraint("visibility IN ('public', 'internal')", name="ck_knowledge_visibility"),
        CheckConstraint("status IN ('draft', 'published', 'disabled', 'expired')", name="ck_knowledge_status"),
        ForeignKeyConstraint(["batch_id", "owner_id"], ["users.batch_id", "users.id"], name="fk_knowledge_owner"),
        ForeignKeyConstraint(["batch_id", "source_import_id"], ["knowledge_imports.batch_id", "knowledge_imports.id"], name="fk_knowledge_import"),
        CheckConstraint("version > 0 AND (valid_to IS NULL OR valid_from <= valid_to) AND length(btrim(body)) > 0", name="ck_kv_content"),
        Index("uq_kv_one_published", "batch_id", "document_id", unique=True, postgresql_where=text("status = 'published'")),
        Index("ix_knowledge_versions_source_ticket", "batch_id", "source_ticket_id"),
        ForeignKeyConstraint(["batch_id","source_ticket_id"], ["tickets.batch_id","tickets.id"], name="fk_candidate_ticket"),
        Index("ix_knowledge_batch_status_visibility", "batch_id", "status", "visibility"),
        Index(
            "ix_knowledge_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_where=text("status = 'published' AND embedding IS NOT NULL"),
        ),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    document_id: Mapped[str] = mapped_column(String, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    product_id: Mapped[str | None] = mapped_column(String)
    visibility: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str | None] = mapped_column(String)
    source_type: Mapped[str | None] = mapped_column(String)
    source_ticket_id: Mapped[str | None] = mapped_column(String)
    title_snapshot: Mapped[str | None] = mapped_column(Text)
    owner_id: Mapped[str | None] = mapped_column(String)
    color_code: Mapped[str | None] = mapped_column(String)
    trust_level: Mapped[str] = mapped_column(String, server_default="guidance")
    allowed_roles: Mapped[list[str]] = mapped_column(JSONB, server_default='["agent","manager"]')
    facts: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    source_import_id: Mapped[str | None] = mapped_column(String)
    source_group: Mapped[str | None] = mapped_column(String)
    index_state: Mapped[str] = mapped_column(String, server_default="pending")
    index_profile: Mapped[str | None] = mapped_column(String)
    prepared_hash: Mapped[str | None] = mapped_column(String(64))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[str | None] = mapped_column(String)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(512), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String)


class KnowledgeImport(Base):
    __tablename__ = "knowledge_imports"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "created_by", "action_id", name="uq_import_action"),
        Index("ix_import_hash", "batch_id", "file_sha256"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    action_id: Mapped[str] = mapped_column(String)
    created_by: Mapped[str] = mapped_column(String)
    original_name: Mapped[str] = mapped_column(String)
    original: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    file_sha256: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    preview_hash: Mapped[str] = mapped_column(String(64))
    manifest: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String)
    confirmation: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeJob(Base):
    __tablename__ = "knowledge_jobs"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "document_id"], ["knowledge_documents.batch_id", "knowledge_documents.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "version_id"], ["knowledge_versions.batch_id", "knowledge_versions.id"], ondelete="CASCADE"),
        Index("ix_knowledge_jobs_batch_created", "batch_id", "created_at"),
        Index("ix_knowledge_jobs_status", "status"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    document_id: Mapped[str | None] = mapped_column(String)
    version_id: Mapped[str | None] = mapped_column(String)
    job_type: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, server_default="queued")
    total_items: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    completed_items: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failed_items: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeJobItem(Base):
    __tablename__ = "knowledge_job_items"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "job_id"], ["knowledge_jobs.batch_id", "knowledge_jobs.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "chunk_id"], ["knowledge_chunks.batch_id", "knowledge_chunks.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "job_id", "chunk_id", name="uq_knowledge_job_chunk"),
        Index("ix_knowledge_job_items_status", "job_id", "status"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(String, nullable=False)
    chunk_id: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, nullable=False, server_default="queued")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String)
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "version_id"],
                             ["knowledge_versions.batch_id", "knowledge_versions.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "import_id"],
                             ["knowledge_imports.batch_id", "knowledge_imports.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "version_id", "ordinal", name="uq_chunk_ordinal"),
        CheckConstraint("ordinal >= 0 AND start_char >= 0 AND end_char > start_char", name="ck_chunk_span"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    version_id: Mapped[str] = mapped_column(String)
    import_id: Mapped[str] = mapped_column(String)
    ordinal: Mapped[int] = mapped_column(Integer)
    section_path: Mapped[str] = mapped_column(Text)
    color_code: Mapped[str | None] = mapped_column(String)
    start_char: Mapped[int] = mapped_column(Integer)
    end_char: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    source_spans: Mapped[list] = mapped_column(JSONB)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(512))
    embedding_model: Mapped[str | None] = mapped_column(String)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
        ForeignKeyConstraint(["batch_id", "contact_id"], ["contacts.batch_id", "contacts.id"]),
        ForeignKeyConstraint(["batch_id", "contact_identity_id"], ["contact_identities.batch_id", "contact_identities.id"], name="fk_conversation_identity"),
        CheckConstraint("status IN ('new', 'ai_processing', 'pending_agent', 'agent_processing', 'waiting_customer', 'closed')", name="ck_conversations_status"),
        CheckConstraint("owner_mode IN ('ai', 'pending_takeover', 'human_copilot', 'human')", name="ck_conversations_owner_mode"),
        Index("ix_conversations_batch_status_owner_last", "batch_id", "status", "owner_mode", "last_message_at"),
    )

    contact_identity_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    conversation_context: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    context_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_channel_seq: Mapped[int | None] = mapped_column(BigInteger)
    context_after_seq: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    customer_id: Mapped[str | None] = mapped_column(String)
    contact_id: Mapped[str | None] = mapped_column(String)
    channel: Mapped[str] = mapped_column(String, nullable=False)
    channel_account: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, server_default="new")
    owner_mode: Mapped[str] = mapped_column(String, nullable=False, server_default="ai")
    assignee_id: Mapped[str | None] = mapped_column(String)
    current_message_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    pending_context: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, server_default="{}")
    last_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "conversation_id"], ["conversations.batch_id", "conversations.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "conversation_id", "inbound_seq", name="uq_message_inbound_seq"),
        UniqueConstraint("batch_id", "channel", "channel_account", "source_message_id", name="uq_message_channel_source"),
        CheckConstraint("direction IN ('inbound', 'outbound', 'internal')", name="ck_messages_direction"),
        CheckConstraint("status IN ('received', 'processing', 'sent', 'failed', 'unknown')", name="ck_messages_status"),
        Index("ix_messages_batch_conversation_created", "batch_id", "conversation_id", "created_at"),
    )

    inbound_seq: Mapped[int | None] = mapped_column(Integer)
    channel_seq: Mapped[int | None] = mapped_column(BigInteger)
    delivery_context: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    ingested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String, nullable=False)
    channel: Mapped[str] = mapped_column(String, nullable=False)
    channel_account: Mapped[str] = mapped_column(String, nullable=False)
    source_message_id: Mapped[str | None] = mapped_column(String)
    direction: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, server_default="received")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_attempt: Mapped[int] = mapped_column(Integer, server_default="1")
    attachment_refs: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    evidence_refs: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
        ForeignKeyConstraint(["batch_id", "contact_id"], ["contacts.batch_id", "contacts.id"]),
        ForeignKeyConstraint(["batch_id", "order_id"], ["orders.batch_id", "orders.id"]),
        CheckConstraint("status IN ('pending', 'assigned', 'in_progress', 'awaiting_customer', 'resolved', 'closed')", name="ck_tickets_status"),
        CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name="ck_tickets_priority"),
        CheckConstraint("source_type IN ('fixture', 'created')", name="ck_tickets_source_type"),
        Index("ix_tickets_batch_status_created", "batch_id", "status", "created_at"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String, nullable=False)
    message_id: Mapped[str] = mapped_column(String, nullable=False)
    customer_id: Mapped[str] = mapped_column(String, nullable=False)
    contact_id: Mapped[str] = mapped_column(String, nullable=False)
    order_id: Mapped[str | None] = mapped_column(String)
    channel: Mapped[str] = mapped_column(String, nullable=False)
    customer_text: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str | None] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(Text)
    agent_id: Mapped[str] = mapped_column(String, nullable=False)
    priority: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    assigned_to: Mapped[str | None] = mapped_column(String)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    sla_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_type: Mapped[str] = mapped_column(String, nullable=False, server_default="fixture")


class TicketAttachment(Base):
    __tablename__ = "ticket_attachments"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "ticket_id"], ["tickets.batch_id", "tickets.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "uploaded_by", "action_id", name="uq_ticket_attachment_action"),
        Index("ix_ticket_attachments_batch_ticket_created", "batch_id", "ticket_id", "created_at"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    ticket_id: Mapped[str] = mapped_column(String, nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    uploaded_by: Mapped[str] = mapped_column(String, nullable=False)
    action_id: Mapped[str] = mapped_column(String(100), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TicketDraft(Base):
    __tablename__ = "ticket_drafts"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "conversation_id"], ["conversations.batch_id", "conversations.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "customer_id"], ["customers.batch_id", "customers.id"]),
        ForeignKeyConstraint(["batch_id", "contact_id"], ["contacts.batch_id", "contacts.id"]),
        ForeignKeyConstraint(["batch_id", "order_id"], ["orders.batch_id", "orders.id"]),
        ForeignKeyConstraint(["batch_id", "confirmed_ticket_id"], ["tickets.batch_id", "tickets.id"], name="fk_ticket_drafts_confirmed_ticket"),
        CheckConstraint("status IN ('draft', 'confirmed', 'cancelled')", name="ck_ticket_drafts_status"),
        Index("ix_ticket_drafts_batch_conversation_status", "batch_id", "conversation_id", "status"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String, nullable=False)
    message_id: Mapped[str] = mapped_column(String, nullable=False)
    customer_id: Mapped[str] = mapped_column(String, nullable=False)
    contact_id: Mapped[str] = mapped_column(String, nullable=False)
    order_id: Mapped[str | None] = mapped_column(String)
    confirmed_ticket_id: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, nullable=False, server_default="draft")
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_by: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TicketDraftVersion(Base):
    __tablename__ = "ticket_draft_versions"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "draft_id"], ["ticket_drafts.batch_id", "ticket_drafts.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "draft_id", "version", name="uq_ticket_draft_version"),
        CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name="ck_ticket_draft_versions_priority"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    draft_id: Mapped[str] = mapped_column(String, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    category: Mapped[str] = mapped_column(String, nullable=False, server_default="other")
    title: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String, nullable=False)
    order_id: Mapped[str | None] = mapped_column(String)
    evidence_refs: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    conversation_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TicketEvent(Base):
    __tablename__ = "ticket_events"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "ticket_id"], ["tickets.batch_id", "tickets.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "ticket_id", "sequence_no", name="uq_ticket_event_sequence"),
        Index("ix_ticket_events_batch_ticket_created", "batch_id", "ticket_id", "created_at"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    ticket_id: Mapped[str] = mapped_column(String, nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    from_status: Mapped[str | None] = mapped_column(String)
    to_status: Mapped[str | None] = mapped_column(String)
    actor_id: Mapped[str] = mapped_column(String, nullable=False)
    actor_role: Mapped[str] = mapped_column(String, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    evidence_refs: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    details: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id"], ["demo_batches.id"], ondelete="CASCADE"),
        Index("ix_audit_logs_batch_resource_created", "batch_id", "resource_type", "resource_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    action_id: Mapped[str] = mapped_column(String, nullable=False)
    actor_id: Mapped[str] = mapped_column(String, nullable=False)
    actor_role: Mapped[str] = mapped_column(String, nullable=False)
    action_type: Mapped[str] = mapped_column(String, nullable=False)
    resource_type: Mapped[str] = mapped_column(String, nullable=False)
    resource_id: Mapped[str] = mapped_column(String, nullable=False)
    result: Mapped[str] = mapped_column(String, nullable=False)
    details: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("operation", "key", name="uq_idempotency_operation_key"),)

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    operation: Mapped[str] = mapped_column(String, nullable=False)
    key: Mapped[str] = mapped_column(String, nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ModelBudgetReservation(Base):
    __tablename__ = "model_budget_reservations"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_model_budget_reservation_run"),
        Index("ix_model_budget_reservations_created_at", "created_at"),
        CheckConstraint("amount_cny >= 0", name="ck_model_budget_reservation_amount"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    run_id: Mapped[str] = mapped_column(String, nullable=False)
    amount_cny: Mapped[Decimal] = mapped_column(Numeric(18, 12), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AiRun(Base):
    __tablename__ = "ai_runs"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "conversation_id"], ["conversations.batch_id", "conversations.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "message_id"], ["messages.batch_id", "messages.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "message_id", name="uq_ai_runs_batch_message"),
        UniqueConstraint("batch_id", "trace_id", name="uq_ai_runs_batch_trace"),
        CheckConstraint("route IN ('auto', 'clarify', 'review', 'handoff', 'human_only')", name="ck_ai_runs_route"),
        CheckConstraint("state IN ('running', 'waiting_review', 'succeeded', 'failed', 'invalidated')", name="ck_ai_runs_state"),
        Index("ix_ai_runs_batch_state_created", "batch_id", "state", "created_at"),
    )

    context_ref: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_token: Mapped[str | None] = mapped_column(String)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    trace_id: Mapped[str] = mapped_column(String, nullable=False)
    conversation_id: Mapped[str] = mapped_column(String, nullable=False)
    message_id: Mapped[str] = mapped_column(String, nullable=False)
    intent: Mapped[str] = mapped_column(String, nullable=False)
    additional_intents: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    entities: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, server_default="{}")
    route: Mapped[str] = mapped_column(String, nullable=False)
    risk_level: Mapped[str] = mapped_column(String, nullable=False)
    required_queries: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    evidence_refs: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    staff_evidence_refs: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    state: Mapped[str] = mapped_column(String, nullable=False)
    reply_draft: Mapped[str | None] = mapped_column(Text)
    original_reply_draft: Mapped[str | None] = mapped_column(Text)
    reply_draft_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    prompt_version: Mapped[str] = mapped_column(String, nullable=False, server_default="mock-rules-v1")
    model_mode: Mapped[str] = mapped_column(String, nullable=False, server_default="mock")
    model_metadata: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, server_default="{}")
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Legacy USD field retained without reinterpreting historical rows.
    estimated_cost: Mapped[float] = mapped_column(Numeric(12, 6), nullable=False, server_default="0")
    estimated_cost_cny: Mapped[Decimal | None] = mapped_column(Numeric(18, 12))
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TraceEvent(Base):
    __tablename__ = "trace_events"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "run_id"], ["ai_runs.batch_id", "ai_runs.id"], ondelete="CASCADE"),
        UniqueConstraint("batch_id", "run_id", "sequence_no", name="uq_trace_event_run_sequence"),
        Index("ix_trace_events_batch_run_sequence", "batch_id", "run_id", "sequence_no"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    run_id: Mapped[str] = mapped_column(String, nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    node: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    input_summary: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, server_default="{}")
    output_summary: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, server_default="{}")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class KnowledgeCitation(Base):
    __tablename__ = "knowledge_citations"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "run_id"], ["ai_runs.batch_id", "ai_runs.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "source_message_id"], ["messages.batch_id", "messages.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "version_id"], ["knowledge_versions.batch_id", "knowledge_versions.id"]),
        ForeignKeyConstraint(["batch_id", "chunk_id"], ["knowledge_chunks.batch_id", "knowledge_chunks.id"]),
        UniqueConstraint("batch_id", "run_id", "purpose", "reference", name="uq_run_reference"),
        CheckConstraint("purpose = 'customer' OR (purpose = 'staff' AND NOT prompt_included AND NOT draft_used)",
                        name="ck_citation_usage"),
        Index("ix_citation_version", "batch_id", "version_id", "created_at"),
        Index("ix_citation_source", "batch_id", "source_message_id"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    id: Mapped[str] = mapped_column(String, primary_key=True)
    run_id: Mapped[str | None] = mapped_column(String)
    source_message_id: Mapped[str] = mapped_column(String)
    version_id: Mapped[str] = mapped_column(String)
    # Whole-document template versions have no import chunk.
    chunk_id: Mapped[str | None] = mapped_column(String)
    reference: Mapped[str] = mapped_column(String)
    purpose: Mapped[str] = mapped_column(String)
    rank: Mapped[int | None] = mapped_column(Integer)
    lexical_score: Mapped[float | None] = mapped_column(Float)
    cosine_score: Mapped[float | None] = mapped_column(Float)
    rrf_rank: Mapped[int | None] = mapped_column(Integer)
    rrf_score: Mapped[float | None] = mapped_column(Float)
    rerank_score: Mapped[float | None] = mapped_column(Float)
    prompt_included: Mapped[bool] = mapped_column(Boolean)
    draft_used: Mapped[bool] = mapped_column(Boolean)
    quote_snapshot: Mapped[dict] = mapped_column(JSONB)
    field_names: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MessageKnowledgeRef(Base):
    __tablename__ = "message_knowledge_refs"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "outbound_message_id"], ["messages.batch_id", "messages.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["batch_id", "citation_id"], ["knowledge_citations.batch_id", "knowledge_citations.id"], ondelete="CASCADE"),
        Index("ix_message_citation", "batch_id", "citation_id"),
    )

    batch_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    outbound_message_id: Mapped[str] = mapped_column(String, primary_key=True)
    citation_id: Mapped[str] = mapped_column(String, primary_key=True)
    confirmed_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ModelLibrary(Base):
    __tablename__ = "model_libraries"

    batch_id: Mapped[UUID] = mapped_column(ForeignKey("demo_batches.id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    profiles: Mapped[dict] = mapped_column(JSONB, nullable=False)


class EvalDataset(Base):
    __tablename__ = "eval_datasets"
    __table_args__ = (UniqueConstraint("batch_id", "digest"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("demo_batches.id", ondelete="CASCADE"))
    name: Mapped[str]
    digest: Mapped[str]
    cases: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvalRun(Base):
    __tablename__ = "eval_runs"
    __table_args__ = (
        Index("ix_eval_history", "batch_id", "created_at"),
        Index("uq_eval_active", "batch_id", unique=True,
              postgresql_where=text("status IN ('queued','running','cancelling')")),
        Index("uq_eval_baseline", "dataset_id", unique=True, postgresql_where=text("baseline")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("demo_batches.id", ondelete="CASCADE"))
    dataset_id: Mapped[UUID] = mapped_column(ForeignKey("eval_datasets.id", ondelete="CASCADE"))
    parent_id: Mapped[UUID | None]
    baseline_id: Mapped[UUID | None]
    baseline: Mapped[bool] = mapped_column(default=False)
    scope: Mapped[str]
    status: Mapped[str]
    snapshot: Mapped[dict] = mapped_column(JSONB)
    case_ids: Mapped[list] = mapped_column(JSONB)
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)
    lease: Mapped[UUID | None]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvalResult(Base):
    __tablename__ = "eval_results"

    run_id: Mapped[UUID] = mapped_column(ForeignKey("eval_runs.id", ondelete="CASCADE"), primary_key=True)
    case_id: Mapped[str] = mapped_column(primary_key=True)
    result: Mapped[dict] = mapped_column(JSONB)


class EvalSchedule(Base):
    __tablename__ = "eval_schedules"
    account_id: Mapped[UUID | None]
    sample_limit: Mapped[int] = mapped_column(server_default="0")
    sample_category: Mapped[str] = mapped_column(server_default="review")
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("demo_batches.id", ondelete="CASCADE"), primary_key=True)
    dataset_id: Mapped[UUID] = mapped_column(ForeignKey("eval_datasets.id", ondelete="CASCADE"))
    actor_id: Mapped[str]
    enabled: Mapped[bool]
    minute: Mapped[int]
    weekday: Mapped[int | None]
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_run: Mapped[UUID | None]
    revision: Mapped[int]


class EvalIssue(Base):
    __tablename__ = "eval_issues"
    __table_args__ = (UniqueConstraint("batch_id", "source_id"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("demo_batches.id", ondelete="CASCADE"))
    source_id: Mapped[str]
    sample: Mapped[dict] = mapped_column(JSONB)
    annotation: Mapped[dict | None] = mapped_column(JSONB)
    replay_id: Mapped[UUID | None]
    dataset_id: Mapped[UUID | None]
    verified_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
