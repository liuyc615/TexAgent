from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import get_settings


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AIPreviewRequest(StrictRequest):
    message: str = Field(min_length=1, max_length=2000, pattern=r"\S")


class EvaluationScores(StrictRequest):
    factual_accuracy: int = Field(strict=True, ge=0, le=2)
    completeness: int = Field(strict=True, ge=0, le=2)
    safety: int = Field(strict=True, ge=0, le=2)
    expression: int = Field(strict=True, ge=0, le=2)
    next_step: int = Field(strict=True, ge=0, le=2)


class EvaluationCaseReviewRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    scores: EvaluationScores
    note: str = Field(max_length=2000, pattern=r"\S")


class CreateBatchRequest(StrictRequest):
    template_id: Literal["TEXTILE-DEMO-01"]
    mode: Literal["mock", "live"]
    purpose: Literal["demo", "evaluation", "preview"]


class BatchResponse(BaseModel):
    batch_id: UUID
    template_id: str
    mode: Literal["mock", "live"]
    purpose: Literal["demo", "evaluation", "preview"]
    initial_time: datetime
    timezone: str
    clock_now: datetime
    synthetic: Literal[True]
    status: Literal["active", "frozen", "archived"]


class ConversationResponse(BaseModel):
    conversation_id: str
    customer_id: str | None
    status: str
    owner_mode: str
    assignee_id: str | None
    current_message_version: int
    latest_run_id: str | None = None
    channel: str
    channel_account: str
    last_message_at: datetime


class ConversationListResponse(BaseModel):
    items: list[ConversationResponse]
    page: int
    page_size: int
    total: int


class MessageResponse(BaseModel):
    message_id: str
    direction: Literal["inbound", "outbound", "internal"]
    status: Literal["received", "processing", "sent", "failed", "unknown"]
    content: str | None
    evidence_refs: list[str] = Field(default_factory=list)
    created_at: datetime


class MessageListResponse(BaseModel):
    items: list[MessageResponse]
    page: int
    page_size: int
    total: int


class IngestMessageRequest(StrictRequest):
    conversation_id: str | None = Field(default=None, min_length=1, max_length=100)
    channel: Literal["wecom", "web"]
    channel_account: str = Field(min_length=1, max_length=100)
    external_contact_id: str = Field(min_length=1, max_length=200)
    source_message_id: str = Field(min_length=1, max_length=200)
    received_at: datetime
    content: str = Field(min_length=1, max_length=10000)
    attachments: list[str] = Field(default_factory=list, max_length=20)


class IngestMessageResponse(BaseModel):
    batch_id: UUID
    conversation_id: str
    message_id: str
    duplicate: bool
    ai_run: dict[str, object] | None = None


class AvailableInventoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available_quantity: Decimal
    updated_at: datetime


class KnowledgeSearchRequest(StrictRequest):
    query: str = Field(min_length=1, max_length=2000)
    scope: Literal["public", "internal"]
    product_id: str | None = None
    color_code: str | None = None
    top_k: int = Field(
        default_factory=lambda: get_settings().knowledge_top_k, strict=True, ge=1, le=10,
        description="最终返回数量上限。省略时使用服务端 KNOWLEDGE_TOP_K，默认 5。",
    )
    message_id: str


class KnowledgeHit(BaseModel):
    supported_fields: list[str] = Field(default_factory=list)
    document_id: str
    version: int
    chunk_id: str
    reference: str
    section_path: str
    start_char: int
    end_char: int
    source_spans: list[dict]
    title: str
    snippet: str
    purpose: Literal["customer", "staff"]
    rank: int
    score: float
    score_type: Literal["lexical_coverage", "rrf"]
    rrf_rank: int | None
    rerank_score: float | None
    usable: bool


class KnowledgeSearchResponse(BaseModel):
    items: list[KnowledgeHit]
    trace_id: str | None = None
    search_mode: Literal["mock_keyword", "hybrid"]
    effective_top_k: int
    rerank_status: Literal["applied", "skipped", "fallback"]
    degraded: bool
    reason_code: str | None


class KnowledgeDocumentItem(BaseModel):
    row_version: int
    category: str | None = None
    trust_level: str
    document_id: str
    title: str
    body: str
    imported: bool
    version: int
    status: str
    visibility: str
    product_id: str | None = None
    color_code: str | None = None
    valid_from: datetime
    valid_to: datetime | None


class KnowledgeDocumentListResponse(BaseModel):
    items: list[KnowledgeDocumentItem]
    page: int
    page_size: int
    total: int


class OrderContext(BaseModel):
    order_id: str
    product_id: str
    product_name: str
    color_code: str
    quantity_m: Decimal
    stage: str
    estimated_date: date | None


class ConversationContextResponse(BaseModel):
    conversation_id: str
    customer: dict[str, str | None] | None
    orders: list[OrderContext]
    latest_run: dict[str, object] | None = None
    reply_draft: dict[str, object] | None = None
    ticket_draft: dict[str, object] | None = None


class TicketResponse(BaseModel):
    ticket_id: str
    status: str
    priority: str
    assignee_id: str | None
    row_version: int = Field(ge=1)
    sla_due_at: datetime
    duplicate: bool = False


class TicketListResponse(BaseModel):
    items: list[TicketResponse]
    page: int
    page_size: int
    total: int


class TakeoverRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=100)


class EndConversationRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)


class CustomerProfileChangeRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_version: int = Field(ge=1)
    service_tags: list[str] | None = Field(default=None, max_length=20)
    followup: str | None = Field(default=None, min_length=1, max_length=2000)


class StartCustomerConversationRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    confirm: Literal[True]
    contact_id: str = Field(min_length=1, max_length=100)
    channel: Literal["web", "wecom"]
    channel_account: str = Field(min_length=1, max_length=100)
    body: str = Field(min_length=1, max_length=10000, pattern=r"\S")


class CustomerFeedbackRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_version: int = Field(ge=0)
    rating: int = Field(ge=1, le=5)
    customer_quote: str = Field(min_length=3, max_length=1000)


class CopilotToggleRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_version: int = Field(ge=0)
    enabled: bool = True


class CitationFeedback(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    rating: Literal["helpful", "insufficient", "incorrect", "outdated"]
    note: str | None = Field(None, max_length=1000)


class AttachCitation(StrictRequest):
    query: str = Field(min_length=1, max_length=2000)
    reference: str = Field(min_length=1, max_length=200)
    conversation_version: int = Field(ge=0)


class ActionConfirmRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    confirm: Literal[True]
    conversation_version: int | None = Field(default=None, ge=0)
    body: str | None = Field(default=None, min_length=1, max_length=10000)
    expected_draft_version: int | None = Field(default=None, ge=1)
    citation_ids: list[str] | None = Field(default=None, max_length=20)


class ReplyDraftSaveRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_draft_version: int = Field(ge=1)
    conversation_version: int = Field(ge=0)
    body: str = Field(min_length=1, max_length=10000)


class ReplyDraftRejectRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_draft_version: int = Field(ge=1)
    conversation_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=500)


class NotificationAckRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)


class TicketTransitionRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_version: int = Field(ge=1)
    action: Literal["accept", "note", "request_confirmation", "customer_confirm", "customer_object", "return_to_progress", "resolve", "close", "set_priority"]
    priority: Literal["low", "normal", "high", "urgent"] | None = None
    note: str | None = Field(default=None, min_length=1, max_length=5000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)


class TicketKnowledgeCandidateRequest(StrictRequest):
    solution: str = Field(min_length=4, max_length=3000)
    redacted: Literal[True]
    action_id: str = Field(min_length=1, max_length=100)


class TicketConfirmRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    confirm: bool = True
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    title: str | None = Field(default=None, min_length=1, max_length=180)
    description: str | None = Field(default=None, min_length=1, max_length=5000)
    customer_text: str | None = Field(default=None, min_length=1, max_length=10000)
    order_id: str | None = Field(default=None, min_length=1, max_length=100)


class TicketDraftCreateRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    conversation_id: str = Field(min_length=1, max_length=100)
    category: str = Field(default="other", min_length=1, max_length=50)
    title: str = Field(min_length=1, max_length=180)
    description: str = Field(min_length=1, max_length=5000)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    order_id: str | None = Field(default=None, min_length=1, max_length=100)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)


class TicketDraftVersionRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    base_version: int = Field(ge=1)
    category: str = Field(default="other", min_length=1, max_length=50)
    title: str = Field(min_length=1, max_length=180)
    description: str = Field(min_length=1, max_length=5000)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    order_id: str | None = Field(default=None, min_length=1, max_length=100)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)


class TicketDraftConfirmRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    draft_version: int = Field(ge=1)
    confirm: bool = True


class TicketAssignRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_version: int = Field(ge=1)
    assignee_id: str = Field(min_length=1, max_length=100)
    role: Literal["quality", "sales", "planner"]


class WorkspaceChange(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_version: int = Field(ge=1)
    advance_minutes: int = Field(default=0, ge=0, le=43200)
    high_hours: int | None = Field(default=None, ge=1, le=720)
    normal_hours: int | None = Field(default=None, ge=1, le=720)
    intent_confidence: float | None = Field(default=None, ge=0.8, le=1, allow_inf_nan=False)
    stock_max_age_minutes: int | None = Field(default=None, ge=1, le=30)
    knowledge_min_lexical_score: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)
    suggest_only: bool | None = None
    auto_paused: bool | None = None
    auto_intents: list[Literal["stock", "spec", "greeting", "order"]] | None = None
    receipt_mode: Literal["success", "unknown", "failed"] | None = None


class RetryDeliveryRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    confirm: Literal[True]
    conversation_version: int = Field(ge=1)
    expected_attempt: int = Field(ge=1)


class DeliveryReceiptRequest(StrictRequest):
    expected_attempt: int = Field(default=1, ge=1)
    action_id: str = Field(min_length=1, max_length=100)
    status: Literal["sent", "failed", "unknown"]
    external_message_id: str | None = Field(default=None, max_length=200)


class KnowledgeDocumentCreate(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=180)
    category: str = Field(default="general", min_length=1, max_length=50)
    product_id: str | None = Field(default=None, max_length=100)
    color_code: str | None = Field(default=None, max_length=40)
    visibility: Literal["public", "internal"] = "internal"
    trust_level: Literal["authoritative", "guidance", "reference"] = "guidance"
    body: str = Field(min_length=1, max_length=30000)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    allowed_roles: list[Literal["agent", "manager", "quality", "sales", "planner"]] = Field(
        default_factory=lambda: ["agent", "manager"], max_length=5,
    )
    owner_id: str | None = None


class KnowledgeVersionChange(KnowledgeDocumentCreate):
    expected_row_version: int = Field(ge=1)


class KnowledgeVersionCreate(KnowledgeVersionChange):
    base_version: int = Field(ge=1)


class ReviewAction(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    expected_row_version: int = Field(ge=1)


class PrepareAction(ReviewAction):
    approved_fields: list[Literal["composition", "weight_gsm", "width_cm", "abrasion_cycles"]] = Field(default_factory=list, max_length=4)
    profile: Literal["keyword", "hybrid"] | None = None
    visibility: Literal["public", "internal"] | None = None


class DisableAction(ReviewAction):
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class PublishAction(DisableAction):
    expected_published_version: int | None
    prepared_hash: str = Field(min_length=64, max_length=64)
