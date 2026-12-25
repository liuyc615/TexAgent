from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
    top_k: int = Field(default=5, ge=1, le=10)
    message_id: str


class KnowledgeHit(BaseModel):
    document_id: str
    version: int
    snippet: str
    score: float
    usable: bool


class KnowledgeSearchResponse(BaseModel):
    items: list[KnowledgeHit]
    trace_id: str | None = None
    search_mode: Literal["local_bge", "mock_keyword"] = "mock_keyword"


class KnowledgeDocumentItem(BaseModel):
    document_id: str
    title: str
    version: int
    status: str
    visibility: str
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
    assignee_id: str = Field(default="CS-01", min_length=1, max_length=100)


class ActionConfirmRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    confirm: bool = True
    conversation_version: int | None = Field(default=None, ge=0)
    body: str | None = Field(default=None, min_length=1, max_length=10000)


class TicketConfirmRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    confirm: bool = True
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    customer_text: str | None = Field(default=None, min_length=1, max_length=10000)
    order_id: str | None = Field(default=None, min_length=1, max_length=100)


class TicketAssignRequest(StrictRequest):
    action_id: str = Field(min_length=1, max_length=100)
    assignee_id: str = Field(min_length=1, max_length=100)
    role: Literal["quality", "sales", "planner"]
