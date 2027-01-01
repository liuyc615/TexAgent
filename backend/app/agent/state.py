from decimal import Decimal
from typing import NotRequired, TypedDict

from app.db.models import (
    Conversation,
    DemoBatch,
    Message,
)


class WorkflowState(TypedDict):
    memory_ref: NotRequired[dict]
    batch: DemoBatch
    message: Message
    conversation: Conversation
    color_mode: NotRequired[str | None]
    intent: str
    additional_intents: list[str]
    entities: dict[str, str]
    route: str
    risk_level: str
    required_queries: list[str]
    complexity: NotRequired[str]
    order_bindings: NotRequired[list[str]]
    evidence_refs: list[str]
    staff_evidence_refs: list[str]
    evidence: list[dict[str, object]]
    trace_events: list[dict[str, object]]
    spec_check: NotRequired[dict]
    reply_draft: NotRequired[str | None]
    deadline: NotRequired[float]
    llm_calls: NotRequired[list[dict[str, object]]]
    live_budget_remaining: NotRequired[Decimal]
    live_budget_block_reason: NotRequired[str | None]
