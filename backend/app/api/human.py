import hashlib
import json
import re
from datetime import UTC, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.services.model_library import resolve_models
from app.services.ai_options import effective_options, merge_options, record_revision
from app.core.timezone import shanghai_time
from app.db.models import (
    AiRun, AuditLog, Contact, ContactIdentity, Conversation, Customer, CustomerFeedback, CustomerFollowup, CustomerOrder, User, Membership, IdempotencyRecord, Message, Ticket,
    TicketDraft, TicketDraftVersion, TicketEvent,
    KnowledgeDocument, KnowledgeVersion,
)
from app.db.session import get_db
from app.dependencies.auth import Actor, current_actor, require
from app.services import citations, conversation_memory as memory
from app.services.authorization import conversation_filter, conversation_for, ticket_for_update, ticket_filter
from app.schemas import (
    WorkspaceChange, NotificationAckRequest, RetryDeliveryRequest, DeliveryReceiptRequest, EndConversationRequest, ActionConfirmRequest, CopilotToggleRequest, TakeoverRequest, TicketAssignRequest, StartCustomerConversationRequest,
    TicketConfirmRequest, TicketDraftConfirmRequest, TicketDraftCreateRequest,
    TicketDraftVersionRequest, TicketKnowledgeCandidateRequest, TicketTransitionRequest, ReplyDraftSaveRequest, ReplyDraftRejectRequest, CustomerProfileChangeRequest, CustomerFeedbackRequest,
)

router = APIRouter(tags=["Human workflow"])


@router.post("/batches/{batch_id}/customers/{customer_id}/conversations", status_code=201,
             summary="从客户档案发起模拟外发会话")
def start_customer_conversation(batch_id: UUID, customer_id: str, body: StartCustomerConversationRequest,
                                actor: Actor = Depends(require("message:send")),
                                db: Session = Depends(get_db)) -> dict:
    if actor.user.role != "agent":
        raise HTTPException(403, {"code": "CUSTOMER_CONVERSATION_START_FORBIDDEN", "message": "当前角色不能从客户档案发起会话"})
    batch = actor.batch
    if batch_id != batch.id:
        raise HTTPException(404, {"code": "BATCH_NOT_FOUND", "message": "批次不可用"})
    db.refresh(batch, with_for_update={"read": True})
    if batch.purpose != "demo" or not batch.is_synthetic or batch.mode != "mock" or batch.status != "active":
        raise HTTPException(409, {"code": "SIMULATED_CHANNEL_UNAVAILABLE", "message": "当前批次不支持发起会话"})
    customer = db.scalar(select(Customer).where(
        Customer.batch_id == batch_id, Customer.id == customer_id,
    ).with_for_update())
    if customer is None:
        raise HTTPException(404, {"code": "CUSTOMER_NOT_FOUND", "message": "客户档案不可用"})
    permitted = db.scalar(select(Conversation.id).where(
        Conversation.batch_id == batch_id, Conversation.customer_id == customer_id,
        conversation_filter(actor),
    ).limit(1)) or db.scalar(select(Ticket.id).where(
        Ticket.batch_id == batch_id, Ticket.customer_id == customer_id, ticket_filter(actor),
    ).limit(1))
    if not permitted:
        raise HTTPException(404, {"code": "CUSTOMER_NOT_FOUND", "message": "客户档案不可用"})
    contact = db.scalar(select(Contact).where(
        Contact.batch_id == batch_id, Contact.id == body.contact_id,
        Contact.customer_id == customer_id,
    ))
    identities = db.scalars(select(ContactIdentity).where(
        ContactIdentity.batch_id == batch_id, ContactIdentity.contact_id == body.contact_id,
        ContactIdentity.channel == body.channel, ContactIdentity.account == body.channel_account,
    ).with_for_update()).all()
    if contact is None or len(identities) != 1:
        raise HTTPException(422, {"code": "CONTACT_CHANNEL_IDENTITY_MISMATCH", "message": "联系人没有匹配的渠道身份"})
    payload = {"customer_id": customer_id, **body.model_dump()}
    existing = _action(actor, db, "start_customer_conversation", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        conversation = db.get(Conversation, (batch_id, existing.resource_id))
        message = db.scalar(select(Message).where(
            Message.batch_id == batch_id, Message.conversation_id == existing.resource_id,
            Message.direction == "outbound", Message.source_message_id == body.action_id,
        ))
        if conversation is None or message is None:
            raise HTTPException(409, {"code": "CONVERSATION_CHANGED", "message": "会话状态已变化，请刷新客户档案"})
        return {"conversation_id": conversation.id, "message_id": message.id,
                "outbound_status": message.status, "duplicate": True}
    conversation_id = f"CV-{uuid4().hex[:12]}"
    message_id = f"MSG-{uuid4().hex[:12]}"
    message_status = simulated_status(batch)
    conversation = Conversation(
        batch_id=batch_id, id=conversation_id, customer_id=customer_id, contact_id=body.contact_id,
        channel=body.channel, channel_account=body.channel_account, contact_identity_id=identities[0].id,
        status="waiting_customer" if message_status == "sent" else "pending_agent",
        owner_mode="human", assignee_id=actor.user.id, current_message_version=1,
        last_message_at=batch.clock_now,
    )
    db.add(conversation)
    db.add(Message(
        batch_id=batch_id, id=message_id, conversation_id=conversation_id,
        channel=body.channel, channel_account=body.channel_account, source_message_id=body.action_id,
        direction="outbound", status=message_status, content=body.body.strip(),
        attachment_refs=[], evidence_refs=[], created_at=batch.clock_now,
    ))
    action = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "start_customer_conversation"),
        IdempotencyRecord.key == body.action_id,
    ))
    if action:
        action.resource_id = conversation_id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
           action_type="start_customer_conversation", resource_type="conversation",
           resource_id=conversation_id, result="succeeded",
           details={"customer_id": customer_id, "contact_id": body.contact_id,
                    "channel": body.channel, "channel_account": body.channel_account,
                    "message_id": message_id, "delivery_status": message_status,
                    "simulated": True})
    db.commit()
    return {"conversation_id": conversation_id, "message_id": message_id,
            "outbound_status": message_status, "duplicate": False}


@router.patch("/batches/{batch_id}/customers/{customer_id}", summary="更新客户服务标签或记录跟进")
def update_customer_profile(batch_id: UUID, customer_id: str, body: CustomerProfileChangeRequest,
                            actor: Actor = Depends(current_actor), db: Session = Depends(get_db)) -> dict:
    if actor.user.role not in {"agent", "sales", "manager"}:
        raise HTTPException(403, {"code": "CUSTOMER_PROFILE_WRITE_FORBIDDEN", "message": "当前角色不能更新客户档案"})
    customer = db.scalar(select(Customer).where(
        Customer.batch_id == batch_id, Customer.id == customer_id,
    ).with_for_update())
    if customer is None:
        raise HTTPException(404, {"code": "CUSTOMER_NOT_FOUND", "message": "客户档案不可用"})
    payload = {"customer_id": customer_id, **body.model_dump()}
    existing = _action(actor, db, "update_customer_profile", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        return {"customer_id": customer_id, "service_tags": customer.service_tags,
                "row_version": customer.row_version, "duplicate": True}
    if customer.row_version != body.expected_version:
        raise HTTPException(409, {"code": "CUSTOMER_VERSION_CONFLICT", "message": "客户档案已更新，请刷新后重试"})
    if body.service_tags is None and body.followup is None:
        raise HTTPException(422, {"code": "CUSTOMER_CHANGE_REQUIRED", "message": "请提供标签或跟进内容"})
    if body.service_tags is not None:
        tags = [" ".join(tag.split()) for tag in body.service_tags]
        if any(not tag or len(tag) > 40 for tag in tags) or len({tag.casefold() for tag in tags}) != len(tags):
            raise HTTPException(422, {"code": "INVALID_CUSTOMER_TAGS", "message": "标签不能为空、不可重复且不能超过 40 字"})
        customer.service_tags = tags
    followup_id = None
    if body.followup:
        followup_id = f"CF-{uuid4().hex[:12]}"
        db.add(CustomerFollowup(batch_id=batch_id, id=followup_id, customer_id=customer_id,
                                actor_id=actor.user.id, actor_role=actor.user.role,
                                content=body.followup.strip(), created_at=actor.batch.clock_now))
    customer.row_version += 1
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "update_customer_profile"),
        IdempotencyRecord.key == body.action_id,
    ))
    if record:
        record.resource_id = customer_id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
           action_type="update_customer_profile", resource_type="customer", resource_id=customer_id,
           result="succeeded", details={"service_tags": customer.service_tags, "followup_id": followup_id,
                                        "followup": body.followup, "row_version": customer.row_version})
    db.commit()
    return {"customer_id": customer_id, "service_tags": customer.service_tags,
            "row_version": customer.row_version, "followup_id": followup_id, "duplicate": False}


@router.put("/batches/{batch_id}/conversations/{conversation_id}/feedback", summary="记录或更正客户满意度反馈")
def save_customer_feedback(batch_id: UUID, conversation_id: str, body: CustomerFeedbackRequest,
                           actor: Actor = Depends(current_actor), db: Session = Depends(get_db)) -> dict:
    if actor.user.role not in {"agent", "manager"}:
        raise HTTPException(403, {"code": "FEEDBACK_WRITE_FORBIDDEN", "message": "当前角色不能登记客户满意度"})
    conversation = conversation_for(db, actor, conversation_id, lock=True)
    if conversation.status != "closed":
        raise HTTPException(409, {"code": "FEEDBACK_REQUIRES_CLOSED_CONVERSATION", "message": "请在会话结束后登记客户反馈"})
    payload = {"conversation_id": conversation_id, **body.model_dump()}
    prior_action = _action(actor, db, "customer_feedback", body.action_id, payload)
    feedback = db.scalar(select(CustomerFeedback).where(
        CustomerFeedback.batch_id == batch_id, CustomerFeedback.conversation_id == conversation_id,
    ).with_for_update())
    if prior_action and prior_action.resource_id != "pending":
        if feedback is None:
            raise HTTPException(409, {"code": "FEEDBACK_CHANGED", "message": "反馈已更新，请重新读取"})
        return {"conversation_id": conversation_id, "rating": feedback.rating,
                "customer_quote": feedback.customer_quote, "row_version": feedback.row_version, "duplicate": True}
    current_version = feedback.row_version if feedback else 0
    if current_version != body.expected_version:
        raise HTTPException(409, {"code": "FEEDBACK_VERSION_CONFLICT", "message": "满意度记录已更新，请刷新后重试"})
    if feedback is None:
        feedback = CustomerFeedback(
            batch_id=batch_id, conversation_id=conversation_id, customer_id=conversation.customer_id,
            rating=body.rating, customer_quote=body.customer_quote.strip(), recorded_by=actor.user.id,
            row_version=1, created_at=actor.batch.clock_now, updated_at=actor.batch.clock_now,
        )
        db.add(feedback)
    else:
        feedback.rating = body.rating
        feedback.customer_quote = body.customer_quote.strip()
        feedback.recorded_by = actor.user.id
        feedback.row_version += 1
        feedback.updated_at = actor.batch.clock_now
    action_record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "customer_feedback"),
        IdempotencyRecord.key == body.action_id,
    ))
    if action_record:
        action_record.resource_id = conversation_id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
           action_type="customer_feedback_recorded", resource_type="conversation", resource_id=conversation_id,
           result="succeeded", details={"rating": body.rating, "row_version": feedback.row_version})
    db.commit()
    return {"conversation_id": conversation_id, "rating": feedback.rating,
            "customer_quote": feedback.customer_quote, "row_version": feedback.row_version, "duplicate": False}


class ClearContextRequest(EndConversationRequest):
    conversation_version: int


@router.post("/batches/{batch_id}/conversations/{conversation_id}/context/clear", summary="清除会话记忆")
def clear_context(batch_id: UUID, conversation_id: str, body: ClearContextRequest,
                  actor: Actor = Depends(require("conversation:takeover")), db: Session = Depends(get_db)):
    conv = conversation_for(db, actor, conversation_id, lock=True)
    prior = _action(actor, db, "clear_context", body.action_id, {"id": conv.id, **body.model_dump()})
    if prior:
        return {"version": body.expected_version + 1, "duplicate": True}
    if (conv.status == "closed" or conv.context_version != body.expected_version
            or conv.current_message_version != body.conversation_version):
        memory.stale()
    memory.clear(conv)
    for run in db.scalars(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.conversation_id == conv.id,
                                              AiRun.state == "waiting_review").with_for_update()):
        if run.context_ref and run.context_ref.get("intent"):
            run.state = "invalidated"
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "clear_context"),
        IdempotencyRecord.key == body.action_id))
    record.resource_id = conv.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="clear_context",
           resource_type="conversation", resource_id=conv.id, result="succeeded",
           details={"version": conv.context_version, "reason": body.reason})
    db.commit()
    return {"version": conv.context_version, "duplicate": False}


@router.post("/batches/{batch_id}/conversations/{conversation_id}:close", summary="结束当前会话")
def close_conversation(batch_id: UUID, conversation_id: str, body: EndConversationRequest,
                       actor: Actor = Depends(require("conversation:takeover")), db: Session = Depends(get_db)) -> dict:
    conversation = conversation_for(db, actor, conversation_id, lock=True)
    payload = {"conversation_id": conversation_id, **body.model_dump()}
    existing = _action(actor, db, "close_conversation", body.action_id, payload)
    if existing and existing.resource_id == conversation.id:
        return {"conversation_id": conversation.id, "status": conversation.status, "duplicate": True}
    if conversation.current_message_version != body.expected_version:
        raise HTTPException(409, {"code": "CONVERSATION_VERSION_CONFLICT", "message": "会话已有新消息，请刷新后重试"})
    if conversation.status == "closed":
        raise HTTPException(409, {"code": "CONVERSATION_CLOSED", "message": "会话已经结束"})
    memory.clear(conversation)
    conversation.status = "closed"
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "close_conversation"),
        IdempotencyRecord.key == body.action_id,
    ))
    record.resource_id = conversation.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="close_conversation",
           resource_type="conversation", resource_id=conversation.id, result="succeeded",
           details={"reason": body.reason, "expected_version": body.expected_version})
    db.commit()
    return {"conversation_id": conversation.id, "status": conversation.status, "duplicate": False}


def _operation(actor: Actor, name: str) -> str:
    return f"{name}:{actor.batch.id}:{actor.account.id}"


def _ticket_sla_hours(batch, priority: str) -> int:
    return batch.policy["high_hours" if priority in {"high", "urgent"} else "normal_hours"]


def _action(actor: Actor, db: Session, operation: str, action_id: str, payload: dict[str, object]) -> IdempotencyRecord | None:
    operation = _operation(actor, operation)
    request_hash = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == operation, IdempotencyRecord.key == action_id))
    if record is not None:
        if record.request_hash != request_hash:
            raise HTTPException(409, detail={"code": "ACTION_ID_REUSED", "message": "action_id 已用于不同请求"})
        return record
    db.add(IdempotencyRecord(operation=operation, key=action_id, request_hash=request_hash, resource_id="pending"))
    db.flush()
    return None


def _audit(
    db: Session,
    *,
    batch_id: UUID,
    action_id: str,
    actor: Actor,
    action_type: str,
    resource_type: str,
    resource_id: str,
    result: str,
    details: dict[str, object] | None = None,
) -> None:
    db.add(AuditLog(
        batch_id=batch_id,
        action_id=action_id,
        actor_id=actor.user.id,
        actor_role=actor.user.role,
        action_type=action_type,
        resource_type=resource_type,
        resource_id=resource_id,
        result=result, created_at=actor.batch.clock_now,
        details=details or {},
    ))


def _ticket_event(
    db: Session, ticket: Ticket, actor: Actor, event_type: str, *,
    from_status: str | None = None, to_status: str | None = None,
    note: str | None = None, evidence_refs: list[str] | None = None,
    details: dict[str, object] | None = None, created_at=None,
) -> TicketEvent:
    last = db.scalar(select(func.max(TicketEvent.sequence_no)).where(
        TicketEvent.batch_id == ticket.batch_id, TicketEvent.ticket_id == ticket.id,
    )) or 0
    event = TicketEvent(
        batch_id=ticket.batch_id, id=f"TE-{uuid4().hex[:12]}", ticket_id=ticket.id,
        created_at=created_at or actor.batch.clock_now, sequence_no=last + 1, event_type=event_type, from_status=from_status,
        to_status=to_status, actor_id=actor.user.id, actor_role=actor.user.role,
        note=note, evidence_refs=evidence_refs or [], details=details or {},
    )
    db.add(event)
    return event


def _draft_response(draft: TicketDraft, version: TicketDraftVersion) -> dict:
    return {
        "draft_id": draft.id, "status": draft.status, "draft_version": version.version,
        "conversation_id": draft.conversation_id, "message_id": draft.message_id,
        "customer_id": draft.customer_id, "contact_id": draft.contact_id,
        "category": version.category, "title": version.title,
        "description": version.description, "priority": version.priority,
        "order_id": version.order_id, "evidence_refs": version.evidence_refs,
        "conversation_version": version.conversation_version,
        "created_by": draft.created_by, "created_at": draft.created_at,
    }


@router.post("/batches/{batch_id}/conversations/{conversation_id}/takeover", summary="客服接管会话")
def takeover(batch_id: UUID, conversation_id: str, body: TakeoverRequest, actor: Actor = Depends(require("conversation:takeover")), db: Session = Depends(get_db)) -> dict:
    conversation = conversation_for(db, actor, conversation_id, lock=True)
    if conversation.current_message_version != body.expected_version:
        raise HTTPException(409, detail={"code": "TAKEOVER_CONFLICT", "message": "会话版本已变化，请刷新后重试"})
    action_payload = {"conversation_id": conversation_id, **body.model_dump()}
    existing = _action(actor, db, "takeover", body.action_id, action_payload)
    if existing and existing.resource_id != "pending":
        return {"conversation_id": conversation.id, "owner_mode": "human_copilot", "status": "agent_processing", "current_message_version": conversation.current_message_version, "duplicate": True}
    stale_runs = db.scalars(select(AiRun).where(
        AiRun.batch_id == batch_id, AiRun.conversation_id == conversation.id,
        AiRun.state == "waiting_review", AiRun.reply_draft.is_not(None),
    ).with_for_update()).all()
    for stale_run in stale_runs:
        stale_run.state = "invalidated"
    memory.clear(conversation)
    conversation.owner_mode = "human_copilot"
    conversation.status = "agent_processing"
    conversation.assignee_id = actor.user.id
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == _operation(actor, "takeover"), IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = conversation.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="takeover", resource_type="conversation", resource_id=conversation.id, result="succeeded", details={"reason": body.reason, "expected_version": body.expected_version})
    db.commit()
    return {"conversation_id": conversation.id, "owner_mode": conversation.owner_mode, "status": conversation.status, "assignee_id": conversation.assignee_id, "current_message_version": conversation.current_message_version, "duplicate": False}


@router.post("/batches/{batch_id}/conversations/{conversation_id}/copilot", summary="切换人工接管后的 AI 辅助模式")
def toggle_copilot(batch_id: UUID, conversation_id: str, body: CopilotToggleRequest, actor: Actor = Depends(require("conversation:takeover")), db: Session = Depends(get_db)) -> dict:
    conversation = conversation_for(db, actor, conversation_id, lock=True)
    if conversation.current_message_version != body.expected_version:
        raise HTTPException(409, detail={"code": "TAKEOVER_CONFLICT", "message": "会话版本已变化，请刷新后重试"})
    action_payload = {"conversation_id": conversation_id, **body.model_dump()}
    if conversation.owner_mode not in {"human", "human_copilot"} or conversation.assignee_id != actor.user.id:
        raise HTTPException(409, {"code": "TAKEOVER_REQUIRED", "message": "请先接管会话"})
    existing = _action(actor, db, "toggle_copilot", body.action_id, action_payload)
    mode = "human_copilot" if body.enabled else "human"
    if existing and existing.resource_id != "pending":
        return {"conversation_id": conversation.id, "owner_mode": mode, "status": "agent_processing", "current_message_version": conversation.current_message_version, "duplicate": True}
    memory.clear(conversation)
    conversation.owner_mode = mode
    conversation.status = "agent_processing"
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == _operation(actor, "toggle_copilot"), IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = conversation.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="toggle_copilot", resource_type="conversation", resource_id=conversation.id, result="succeeded", details={"enabled": body.enabled})
    db.commit()
    return {"conversation_id": conversation.id, "owner_mode": conversation.owner_mode, "status": conversation.status, "assignee_id": conversation.assignee_id, "current_message_version": conversation.current_message_version, "duplicate": False}


@router.post("/batches/{batch_id}/conversations/{conversation_id}/resume-ai", summary="将人工接管会话交回 AI")
def resume_ai(batch_id: UUID, conversation_id: str, body: CopilotToggleRequest, actor: Actor = Depends(require("conversation:takeover")), db: Session = Depends(get_db)) -> dict:
    conversation = conversation_for(db, actor, conversation_id, lock=True)
    if conversation.current_message_version != body.expected_version:
        raise HTTPException(409, detail={"code": "TAKEOVER_CONFLICT", "message": "会话版本已变化，请刷新后重试"})
    if conversation.owner_mode not in {"human", "human_copilot"}:
        raise HTTPException(409, detail={"code": "NOT_HUMAN_OWNED", "message": "当前会话不在人工接管状态"})
    action_payload = {"conversation_id": conversation_id, **body.model_dump()}
    existing = _action(actor, db, "resume_ai", body.action_id, action_payload)
    if existing and existing.resource_id != "pending":
        return {"conversation_id": conversation.id, "owner_mode": "ai", "status": "waiting_customer", "current_message_version": conversation.current_message_version, "duplicate": True}
    conversation.owner_mode = "ai"
    conversation.assignee_id = None
    memory.clear(conversation)
    conversation.status = "waiting_customer"
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == _operation(actor, "resume_ai"), IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = conversation.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="resume_ai", resource_type="conversation", resource_id=conversation.id, result="succeeded")
    db.commit()
    return {"conversation_id": conversation.id, "owner_mode": conversation.owner_mode, "status": conversation.status, "assignee_id": conversation.assignee_id, "current_message_version": conversation.current_message_version, "duplicate": False}


def simulated_status(batch):
    mode = batch.policy["receipt_mode"]
    return "sent" if mode == "success" else mode


def apply_delivery(conversation, message, run, current=True):
    if run and run.state != "invalidated":
        run.state = {"sent": "succeeded", "unknown": "waiting_review", "failed": "failed"}[message.status]
    if not current or (message.id.endswith("-AI") and conversation.owner_mode != "ai"):
        return
    if message.status == "sent":
        if run and conversation.owner_mode == "pending_takeover":
            conversation.owner_mode = "ai"
        conversation.status = "waiting_customer"
    else:
        conversation.status = "pending_agent"


def check_pending(db, conversation, content):
    if db.scalar(select(Message.id).where(
        Message.batch_id == conversation.batch_id, Message.conversation_id == conversation.id,
        Message.direction == "outbound", Message.status == "unknown", Message.content == content,
    ).limit(1)):
        raise HTTPException(409, {"code": "RECEIPT_PENDING", "message": "相同消息回执待核对，请勿重复发送"})


def check_inventory(db, batch_id, batch, run):
    if run and (run.model_metadata or {}).get("color_mode") and run.evidence_refs:
        from app.agent.tools.stock import query_colors

        current = query_colors(db, batch, run.entities["product_id"], run.model_metadata["color_mode"])
        if current.get("reference") not in run.evidence_refs:
            raise HTTPException(409, {"code": "STOCK_STALE", "message": "色号或库存已变化，请重新核实"})
        return
    if run and ((run.model_metadata or {}).get("execution") or (run.model_metadata or {}).get("v2")):
        from app.agent.recheck import verify_dependencies
        return verify_dependencies(db,batch,run)
    if run and run.intent == "stock" and any(r.startswith("inventory:") for r in run.evidence_refs):
        from app.db.models import InventorySnapshot
        snapshot = db.scalar(select(InventorySnapshot).where(
            InventorySnapshot.batch_id == batch_id, InventorySnapshot.product_id == run.entities.get("product_id"),
            InventorySnapshot.color_code == run.entities.get("color_code"),
        ).order_by(InventorySnapshot.updated_at.desc()).limit(1))
        if (not snapshot or snapshot.updated_at < batch.clock_now - timedelta(
                minutes=batch.policy["stock_max_age_minutes"])
                or not any(ref.endswith((shanghai_time(snapshot.updated_at).isoformat(),
                                         snapshot.updated_at.astimezone(UTC).isoformat()))
                           for ref in run.evidence_refs)):
            raise HTTPException(409, {"code": "STOCK_STALE", "message": "库存已变化或过期，请重新核实"})


@router.post("/batches/{batch_id}/runs/{run_id}:send", status_code=202, summary="客服确认发送回复草稿")
def send_reply(batch_id: UUID, run_id: str, body: ActionConfirmRequest, actor: Actor = Depends(require("message:send")), db: Session = Depends(get_db)) -> dict:
    batch = actor.batch
    run = db.get(AiRun, (batch_id, run_id))
    if run is None:
        raise HTTPException(404, detail={"code": "AI_RUN_NOT_FOUND", "message": "AI 运行记录不存在"})
    conversation = conversation_for(db, actor, run.conversation_id, lock=True)
    db.refresh(batch, with_for_update={"read": True})
    db.refresh(run, with_for_update=True)
    if not body.confirm:
        raise HTTPException(400, detail={"code": "CONFIRM_REQUIRED", "message": "发送前必须明确确认"})
    existing = _action(actor, db, "send_reply", body.action_id, {"run_id": run_id, **body.model_dump()})
    if existing and existing.resource_id != "pending":
        return {"outbound_message_id": existing.resource_id, "outbound_status": db.get(Message, (batch_id, existing.resource_id)).status, "duplicate": True, "run_id": run_id, "owner_mode": conversation.owner_mode, "current_message_version": conversation.current_message_version}
    if body.conversation_version is not None and conversation.current_message_version != body.conversation_version:
        raise HTTPException(409, detail={"code": "STALE_CONVERSATION", "message": "会话已更新，请刷新草稿"})
    memory.check(db, batch, conversation, run)
    if run.context_ref and run.context_ref.get("intent") and (
            body.expected_draft_version is None or body.conversation_version is None):
        memory.stale()
    if body.expected_draft_version is not None and run.reply_draft_version != body.expected_draft_version:
        raise HTTPException(409, detail={"code": "STALE_DRAFT", "message": "回复草稿已更新，请重新核对并确认"})
    if run.route in {"auto", "clarify"} and db.get(Message, (batch_id, run.id + "-AI")):
        raise HTTPException(409, {"code": "DELIVERY_EXISTS", "message": "已提交发送，请在原消息核对回执"})
    if run.route in {"auto", "clarify"} or run.state != "waiting_review" or not run.reply_draft:
        raise HTTPException(409, detail={"code": "DRAFT_INVALIDATED", "message": "当前回复草稿已失效，请基于最新消息重新处理"})
    if ((run.model_metadata or {}).get("execution") or (run.model_metadata or {}).get("v2") or (run.model_metadata or {}).get("color_mode")
            or (run.context_ref and run.context_ref.get("intent"))):
        check_inventory(db, batch_id, batch, run)
    content = body.body or run.reply_draft
    if not content:
        raise HTTPException(409, detail={"code": "DRAFT_EMPTY", "message": "没有可发送的回复草稿"})
    latest_message = db.scalar(select(Message).where(Message.batch_id == batch_id, Message.conversation_id == conversation.id).order_by(Message.created_at.desc()).limit(1))
    message_created_at = latest_message.created_at + timedelta(microseconds=1) if latest_message else batch.clock_now
    message_id = f"MSG-{uuid4().hex[:12]}"
    check_pending(db, conversation, content)
    selected = citations.for_send(db, batch, conversation, body, run)
    outbound = Message(batch_id=batch_id, id=message_id, conversation_id=conversation.id, channel=conversation.channel, channel_account=conversation.channel_account, source_message_id=body.action_id, direction="outbound", status=simulated_status(batch), content=content, attachment_refs=[], evidence_refs=[c.reference for c in selected], created_at=message_created_at)
    memory.bind(outbound, run, db.get(Message, (batch_id, run.message_id)), conversation)
    db.add(outbound)
    citations.link(db, outbound, selected, actor.user.id)
    run.reply_draft = None
    apply_delivery(conversation, outbound, run)
    memory.delivered(conversation, outbound, batch.clock_now)
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == _operation(actor, "send_reply"), IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = message_id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="send_reply", resource_type="conversation", resource_id=conversation.id, result="succeeded", details={"delivery_status": outbound.status, "citation_ids": [c.id for c in selected], "run_id": run_id, "message_id": message_id, "draft_version": body.expected_draft_version or run.reply_draft_version, "final_body": content, "conversation_version": body.conversation_version})
    db.commit()
    return {"outbound_message_id": message_id, "outbound_status": outbound.status, "duplicate": False, "run_id": run_id, "owner_mode": conversation.owner_mode, "current_message_version": conversation.current_message_version}


@router.put("/batches/{batch_id}/runs/{run_id}/draft", summary="保存客服编辑后的回复草稿")
def save_reply_draft(batch_id: UUID, run_id: str, body: ReplyDraftSaveRequest,
                     actor: Actor = Depends(require("message:send")), db: Session = Depends(get_db)) -> dict:
    run = db.get(AiRun, (batch_id, run_id))
    if run is None:
        raise HTTPException(404, {"code": "AI_RUN_NOT_FOUND", "message": "AI 运行记录不存在"})
    conversation = conversation_for(db, actor, run.conversation_id, lock=True)
    db.refresh(run, with_for_update=True)
    if conversation.status == "closed" or conversation.current_message_version != body.conversation_version:
        raise HTTPException(409, {"code": "STALE_CONVERSATION", "message": "会话已更新或结束，请刷新后重试"})
    payload = {"run_id": run_id, **body.model_dump()}
    existing = _action(actor, db, "save_reply_draft", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        return {"run_id": run_id, "draft_version": run.reply_draft_version, "body": run.reply_draft, "duplicate": True}
    memory.check(db, actor.batch, conversation, run)
    if run.reply_draft_version != body.expected_draft_version:
        raise HTTPException(409, {"code": "STALE_DRAFT", "message": "回复草稿版本已变化，请刷新后重试"})
    if run.route in {"auto", "clarify"} or run.state != "waiting_review" or not run.reply_draft:
        raise HTTPException(409, {"code": "DRAFT_NOT_EDITABLE", "message": "当前草稿不可编辑"})
    run.reply_draft = body.body
    run.reply_draft_version += 1
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "save_reply_draft"), IdempotencyRecord.key == body.action_id,
    ))
    if record:
        record.resource_id = run.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="save_reply_draft",
           resource_type="ai_run", resource_id=run.id, result="succeeded",
           details={"draft_version": run.reply_draft_version, "body": body.body,
                    "conversation_version": body.conversation_version})
    db.commit()
    return {"run_id": run.id, "draft_version": run.reply_draft_version, "body": run.reply_draft, "duplicate": False}


@router.post("/batches/{batch_id}/runs/{run_id}/draft:reject", summary="拒绝并作废回复草稿")
def reject_reply_draft(batch_id: UUID, run_id: str, body: ReplyDraftRejectRequest,
                       actor: Actor = Depends(require("message:send")), db: Session = Depends(get_db)) -> dict:
    run = db.get(AiRun, (batch_id, run_id))
    if run is None:
        raise HTTPException(404, {"code": "AI_RUN_NOT_FOUND", "message": "AI 运行记录不存在"})
    conversation = conversation_for(db, actor, run.conversation_id, lock=True)
    db.refresh(run, with_for_update=True)
    if conversation.current_message_version != body.conversation_version:
        raise HTTPException(409, {"code": "STALE_CONVERSATION", "message": "会话已更新，请刷新后重试"})
    payload = {"run_id": run_id, **body.model_dump()}
    existing = _action(actor, db, "reject_reply_draft", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        return {"run_id": run_id, "state": run.state, "duplicate": True}
    if run.route in {"auto", "clarify"} or run.state != "waiting_review" or not run.reply_draft:
        raise HTTPException(409, {"code": "DRAFT_NOT_REJECTABLE", "message": "当前回复草稿已处理或失效"})
    if run.reply_draft_version != body.expected_draft_version:
        raise HTTPException(409, {"code": "STALE_DRAFT", "message": "回复草稿版本已变化，请刷新后重试"})
    run.reply_draft = None
    run.state = "invalidated"
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "reject_reply_draft"), IdempotencyRecord.key == body.action_id,
    ))
    if record:
        record.resource_id = run.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
           action_type="reject_reply_draft", resource_type="ai_run", resource_id=run.id,
           result="succeeded", details={"reason": body.reason, "draft_version": body.expected_draft_version,
                                        "conversation_version": body.conversation_version})
    db.commit()
    return {"run_id": run.id, "state": run.state, "duplicate": False}


@router.post("/batches/{batch_id}/conversations/{conversation_id}/messages:send", status_code=202, summary="客服发送人工回复")
def send_human_message(batch_id: UUID, conversation_id: str, body: ActionConfirmRequest, actor: Actor = Depends(require("message:send")), db: Session = Depends(get_db)) -> dict:
    batch = actor.batch
    conversation = conversation_for(db, actor, conversation_id, lock=True)
    if conversation.owner_mode not in {"human", "human_copilot"}:
        raise HTTPException(409, detail={"code": "HUMAN_OWNERSHIP_REQUIRED", "message": "只有人工接管会话可以直接发送人工回复"})
    if not body.confirm:
        raise HTTPException(400, detail={"code": "CONFIRM_REQUIRED", "message": "发送前必须明确确认"})
    if body.conversation_version is not None and conversation.current_message_version != body.conversation_version:
        raise HTTPException(409, detail={"code": "STALE_CONVERSATION", "message": "会话已更新，请刷新后重试"})
    if not body.body:
        raise HTTPException(409, detail={"code": "DRAFT_EMPTY", "message": "没有可发送的回复内容"})
    payload = {"conversation_id": conversation_id, **body.model_dump()}
    existing = _action(actor, db, "send_human_reply", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        return {"outbound_message_id": existing.resource_id, "outbound_status": db.get(Message, (batch_id, existing.resource_id)).status, "owner_mode": conversation.owner_mode, "duplicate": True, "current_message_version": conversation.current_message_version}
    latest_message = db.scalar(select(Message).where(Message.batch_id == batch_id, Message.conversation_id == conversation.id).order_by(Message.created_at.desc()).limit(1))
    message_created_at = latest_message.created_at + timedelta(microseconds=1) if latest_message else batch.clock_now
    message_id = f"MSG-{uuid4().hex[:12]}"
    db.refresh(batch, with_for_update={"read": True})
    check_pending(db, conversation, body.body)
    selected = citations.for_send(db, batch, conversation, body)
    outbound = Message(batch_id=batch_id, id=message_id, conversation_id=conversation.id, channel=conversation.channel, channel_account=conversation.channel_account, source_message_id=body.action_id, direction="outbound", status=simulated_status(batch), content=body.body, attachment_refs=[], evidence_refs=[c.reference for c in selected], created_at=message_created_at)
    db.add(outbound)
    citations.link(db, outbound, selected, actor.user.id)
    conversation.status = "waiting_customer"
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == _operation(actor, "send_human_reply"), IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = message_id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="send_human_reply", resource_type="conversation", resource_id=conversation.id, result="succeeded", details={"delivery_status": outbound.status, "message_id": message_id, "citation_ids": [c.id for c in selected]})
    db.commit()
    return {"outbound_message_id": message_id, "outbound_status": outbound.status, "owner_mode": conversation.owner_mode, "duplicate": False, "current_message_version": conversation.current_message_version}


@router.post("/batches/{batch_id}/ticket-drafts", status_code=201, summary="保存工单草稿")
def create_ticket_draft(batch_id: UUID, body: TicketDraftCreateRequest, actor: Actor = Depends(require("ticket:create")), db: Session = Depends(get_db)) -> dict:
    conversation = conversation_for(db, actor, body.conversation_id, lock=True)
    if not conversation.customer_id or not conversation.contact_id:
        raise HTTPException(409, detail={"code": "CUSTOMER_CONTEXT_REQUIRED", "message": "缺少客户上下文，无法保存工单草稿"})
    latest_message = db.scalar(select(Message).where(
        Message.batch_id == batch_id, Message.conversation_id == conversation.id,
        Message.direction == "inbound", (Message.ingested_at.is_(None) | Message.inbound_seq.is_not(None)),
    ).order_by(Message.inbound_seq.desc().nullslast(), Message.created_at.desc(), Message.id.desc()).limit(1))
    order_id = body.order_id
    if order_id:
        order = db.get(CustomerOrder, (batch_id, order_id))
        if not order or order.customer_id != conversation.customer_id:
            raise HTTPException(404, detail={"code": "ORDER_UNAVAILABLE", "message": "当前客户没有可关联的订单"})
    payload = body.model_dump()
    existing = _action(actor, db, "create_ticket_draft", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        draft = db.get(TicketDraft, (batch_id, existing.resource_id))
        version = db.scalar(select(TicketDraftVersion).where(
            TicketDraftVersion.batch_id == batch_id, TicketDraftVersion.draft_id == draft.id,
            TicketDraftVersion.version == 1,
        )) if draft else None
        if draft and version:
            return _draft_response(draft, version) | {"duplicate": True}
    draft = TicketDraft(
        batch_id=batch_id, id=f"TD-{uuid4().hex[:12]}", conversation_id=conversation.id,
        message_id=latest_message.id if latest_message else "", customer_id=conversation.customer_id,
        contact_id=conversation.contact_id, order_id=order_id, created_by=actor.user.id,
    )
    version = TicketDraftVersion(
        batch_id=batch_id, id=f"TDV-{uuid4().hex[:12]}", draft_id=draft.id, version=1,
        category=body.category, title=body.title, description=body.description,
        priority=body.priority, order_id=order_id, evidence_refs=body.evidence_refs,
        conversation_version=conversation.current_message_version, created_by=actor.user.id,
    )
    db.add_all([draft, version])
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "create_ticket_draft"),
        IdempotencyRecord.key == body.action_id,
    ))
    if record:
        record.resource_id = draft.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
           action_type="create_ticket_draft", resource_type="ticket_draft",
           resource_id=draft.id, result="succeeded", details={"version": 1})
    db.commit()
    return _draft_response(draft, version) | {"duplicate": False}


@router.get("/batches/{batch_id}/ticket-drafts/{draft_id}", summary="查询工单草稿")
def get_ticket_draft(batch_id: UUID, draft_id: str, actor: Actor = Depends(require("ticket:read")), db: Session = Depends(get_db)) -> dict:
    draft = db.get(TicketDraft, (batch_id, draft_id))
    if not draft:
        raise HTTPException(404, detail={"code": "TICKET_DRAFT_NOT_FOUND", "message": "工单草稿不存在"})
    conversation_for(db, actor, draft.conversation_id)
    version = db.scalar(select(TicketDraftVersion).where(
        TicketDraftVersion.batch_id == batch_id, TicketDraftVersion.draft_id == draft.id,
        TicketDraftVersion.version == draft.current_version,
    ))
    if not version:
        raise HTTPException(409, detail={"code": "TICKET_DRAFT_VERSION_MISSING", "message": "工单草稿版本不存在"})
    return _draft_response(draft, version)


@router.post("/batches/{batch_id}/ticket-drafts/{draft_id}/versions", status_code=201, summary="编辑工单草稿版本")
def create_ticket_draft_version(batch_id: UUID, draft_id: str, body: TicketDraftVersionRequest, actor: Actor = Depends(require("ticket:create")), db: Session = Depends(get_db)) -> dict:
    draft = db.get(TicketDraft, (batch_id, draft_id))
    if not draft:
        raise HTTPException(404, detail={"code": "TICKET_DRAFT_NOT_FOUND", "message": "工单草稿不存在"})
    conversation = conversation_for(db, actor, draft.conversation_id, lock=True)
    db.refresh(draft, with_for_update=True)
    payload = body.model_dump()
    existing = _action(actor, db, "create_ticket_draft_version", body.action_id, payload | {"draft_id": draft_id})
    if existing and existing.resource_id != "pending":
        version = db.get(TicketDraftVersion, (batch_id, existing.resource_id))
        if version:
            return _draft_response(draft, version) | {"duplicate": True}
    if draft.status != "draft":
        raise HTTPException(409, detail={"code": "DRAFT_ALREADY_CONFIRMED", "message": "已确认的工单草稿不能继续编辑"})
    if body.base_version != draft.current_version or conversation.current_message_version != db.scalar(select(TicketDraftVersion.conversation_version).where(
        TicketDraftVersion.batch_id == batch_id, TicketDraftVersion.draft_id == draft.id,
        TicketDraftVersion.version == draft.current_version,
    )):
        raise HTTPException(409, detail={"code": "STALE_DRAFT", "message": "会话或草稿版本已变化，请刷新后编辑"})
    if body.order_id:
        order = db.get(CustomerOrder, (batch_id, body.order_id))
        if not order or order.customer_id != conversation.customer_id:
            raise HTTPException(404, detail={"code": "ORDER_UNAVAILABLE", "message": "当前客户没有可关联的订单"})
    next_version = draft.current_version + 1
    version = TicketDraftVersion(
        batch_id=batch_id, id=f"TDV-{uuid4().hex[:12]}", draft_id=draft.id, version=next_version,
        category=body.category, title=body.title, description=body.description,
        priority=body.priority, order_id=body.order_id, evidence_refs=body.evidence_refs,
        conversation_version=conversation.current_message_version, created_by=actor.user.id,
    )
    draft.updated_at = func.now()
    draft.current_version = next_version
    draft.order_id = body.order_id
    db.add(version)
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "create_ticket_draft_version"),
        IdempotencyRecord.key == body.action_id,
    ))
    if record:
        record.resource_id = version.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
           action_type="edit_ticket_draft", resource_type="ticket_draft",
           resource_id=draft.id, result="succeeded", details={"version": next_version})
    db.commit()
    return _draft_response(draft, version) | {"duplicate": False}


@router.post("/batches/{batch_id}/ticket-drafts/{draft_id}:confirm", status_code=201, summary="确认工单草稿建单")
def confirm_ticket_draft(batch_id: UUID, draft_id: str, body: TicketDraftConfirmRequest, response: Response, actor: Actor = Depends(require("ticket:create")), db: Session = Depends(get_db)) -> dict:
    draft = db.get(TicketDraft, (batch_id, draft_id))
    if not draft:
        raise HTTPException(404, detail={"code": "TICKET_DRAFT_NOT_FOUND", "message": "工单草稿不存在"})
    conversation = conversation_for(db, actor, draft.conversation_id, lock=True)
    db.refresh(draft, with_for_update=True)
    if not body.confirm:
        raise HTTPException(400, detail={"code": "CONFIRM_REQUIRED", "message": "建单前必须明确确认"})
    payload = body.model_dump() | {"draft_id": draft_id}
    existing = _action(actor, db, "confirm_ticket_draft", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        response.status_code = status.HTTP_200_OK
        ticket = db.get(Ticket, (batch_id, existing.resource_id))
        if ticket:
            return {"ticket_id": ticket.id, "status": ticket.status, "priority": ticket.priority, "assignee_id": ticket.assigned_to, "row_version": ticket.row_version, "sla_due_at": ticket.sla_due_at, "created_action_id": body.action_id, "duplicate": True}
    if body.draft_version != draft.current_version:
        raise HTTPException(409, {"code": "STALE_DRAFT", "message": "草稿版本已变化"})
    if draft.status == "confirmed" and draft.confirmed_ticket_id:
        ticket = db.get(Ticket, (batch_id, draft.confirmed_ticket_id))
        if ticket:
            record = db.scalar(select(IdempotencyRecord).where(
                IdempotencyRecord.operation == _operation(actor, "confirm_ticket_draft"),
                IdempotencyRecord.key == body.action_id))
            record.resource_id = ticket.id
            db.commit()
            response.status_code = status.HTTP_200_OK
            return {"ticket_id": ticket.id, "status": ticket.status, "priority": ticket.priority, "assignee_id": ticket.assigned_to, "row_version": ticket.row_version, "sla_due_at": ticket.sla_due_at, "created_action_id": body.action_id, "duplicate": True}
    if draft.status != "draft":
        raise HTTPException(409, detail={"code": "DRAFT_NOT_EDITABLE", "message": "工单草稿不可继续确认"})
    version = db.get(TicketDraftVersion, (batch_id, f"{draft_id}-v{body.draft_version}"))
    if version is None:
        version = db.scalar(select(TicketDraftVersion).where(
            TicketDraftVersion.batch_id == batch_id, TicketDraftVersion.draft_id == draft_id,
            TicketDraftVersion.version == body.draft_version,
        ))
    if not version or draft.current_version != body.draft_version or conversation.current_message_version != version.conversation_version:
        raise HTTPException(409, detail={"code": "STALE_DRAFT", "message": "工单草稿或会话已更新，请刷新后确认"})
    latest_message = db.scalar(select(Message).where(
        Message.batch_id == batch_id, Message.conversation_id == conversation.id,
        Message.direction == "inbound", (Message.ingested_at.is_(None) | Message.inbound_seq.is_not(None)),
    ).order_by(Message.inbound_seq.desc().nullslast(), Message.created_at.desc(), Message.id.desc()).limit(1))
    db.refresh(actor.batch, with_for_update={"read": True})
    ticket = Ticket(
        batch_id=batch_id, id=f"TK-{uuid4().hex[:10].upper()}", conversation_id=conversation.id,
        message_id=latest_message.id if latest_message else draft.message_id, customer_id=draft.customer_id,
        contact_id=draft.contact_id, order_id=version.order_id, channel=conversation.channel,
        customer_text=latest_message.content if latest_message else "", title=version.title,
        description=version.description, agent_id=actor.user.id, priority=version.priority,
        status="pending", assigned_to=None,
        sla_due_at=actor.batch.clock_now + timedelta(hours=_ticket_sla_hours(actor.batch, version.priority)),
        created_at=actor.batch.clock_now, source_type="created",
    )
    db.add(ticket)
    db.flush()
    draft.status = "confirmed"
    draft.confirmed_ticket_id = ticket.id
    memory.clear(conversation)
    conversation.owner_mode = "human"
    conversation.assignee_id = actor.user.id
    conversation.status = "agent_processing"
    db.flush()
    _ticket_event(db, ticket, actor, "created", to_status="pending", note=version.description,
                  evidence_refs=version.evidence_refs, details={"draft_id": draft.id, "draft_version": version.version})
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "confirm_ticket_draft"),
        IdempotencyRecord.key == body.action_id,
    ))
    if record:
        record.resource_id = ticket.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
           action_type="confirm_ticket", resource_type="ticket", resource_id=ticket.id,
           result="succeeded", details={"draft_id": draft.id, "draft_version": version.version})
    db.commit()
    return {"ticket_id": ticket.id, "status": ticket.status, "priority": ticket.priority,
            "assignee_id": ticket.assigned_to, "row_version": ticket.row_version,
            "sla_due_at": ticket.sla_due_at, "created_action_id": body.action_id, "duplicate": False}


@router.post("/batches/{batch_id}/conversations/{conversation_id}/tickets:confirm", status_code=201, summary="客服确认创建工单")
def confirm_ticket(batch_id: UUID, conversation_id: str, body: TicketConfirmRequest, response: Response, actor: Actor = Depends(require("ticket:create")), db: Session = Depends(get_db)) -> dict:
    batch = actor.batch
    conversation = conversation_for(db, actor, conversation_id, lock=True)
    if not body.confirm:
        raise HTTPException(400, detail={"code": "CONFIRM_REQUIRED", "message": "建单前必须明确确认"})
    if not conversation.customer_id or not conversation.contact_id:
        raise HTTPException(409, detail={"code": "CUSTOMER_CONTEXT_REQUIRED", "message": "缺少客户上下文，无法建单"})
    payload = {"conversation_id": conversation_id, **body.model_dump()}
    existing = _action(actor, db, "confirm_ticket", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        response.status_code = status.HTTP_200_OK
        ticket = db.get(Ticket, (batch_id, existing.resource_id))
        if ticket:
            return {"ticket_id": ticket.id, "status": ticket.status, "priority": ticket.priority, "assignee_id": ticket.assigned_to, "row_version": ticket.row_version, "sla_due_at": ticket.sla_due_at, "created_action_id": body.action_id, "duplicate": True}
    latest_message = db.scalar(select(Message).where(Message.batch_id == batch_id, Message.conversation_id == conversation_id, Message.direction == "inbound", (Message.ingested_at.is_(None) | Message.inbound_seq.is_not(None))).order_by(Message.inbound_seq.desc().nullslast(), Message.created_at.desc()).limit(1))
    latest_run = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.conversation_id == conversation_id).order_by(AiRun.created_at.desc()).limit(1))
    order_id = body.order_id or (latest_run.entities.get("order_id") if latest_run else None)
    if order_id:
        order = db.get(CustomerOrder, (batch_id, order_id))
        if not order or order.customer_id != conversation.customer_id:
            if body.order_id:
                raise HTTPException(404, {"code": "ORDER_UNAVAILABLE", "message": "当前客户没有可关联的订单"})
            order_id = None
    db.refresh(actor.batch, with_for_update={"read": True})
    ticket = Ticket(batch_id=batch_id, id=f"TK-{uuid4().hex[:10].upper()}", conversation_id=conversation.id, message_id=latest_message.id if latest_message else "", customer_id=conversation.customer_id, contact_id=conversation.contact_id, order_id=order_id, channel=conversation.channel, customer_text=body.customer_text or (latest_message.content if latest_message else ""), title=body.title, description=body.description, agent_id=actor.user.id, priority=body.priority, status="pending", assigned_to=None, sla_due_at=batch.clock_now + timedelta(hours=_ticket_sla_hours(batch, body.priority)), created_at=batch.clock_now, source_type="created")
    db.add(ticket)
    memory.clear(conversation)
    conversation.owner_mode = "human"
    conversation.assignee_id = actor.user.id
    conversation.status = "agent_processing"
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == _operation(actor, "confirm_ticket"), IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = ticket.id
    db.flush()
    _ticket_event(db, ticket, actor, "created", to_status="pending", note=body.description,
                  details={"legacy_confirm": True})
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="confirm_ticket", resource_type="ticket", resource_id=ticket.id, result="succeeded", details={"priority": body.priority})
    db.commit()
    return {"ticket_id": ticket.id, "status": ticket.status, "priority": ticket.priority, "assignee_id": ticket.assigned_to, "row_version": ticket.row_version, "sla_due_at": ticket.sla_due_at, "created_action_id": body.action_id, "duplicate": False}


@router.post("/batches/{batch_id}/tickets/{ticket_id}:assign", summary="分派工单")
def assign_ticket(batch_id: UUID, ticket_id: str, body: TicketAssignRequest, actor: Actor = Depends(require("ticket:assign")), db: Session = Depends(get_db)) -> dict:
    ticket = ticket_for_update(db, actor, ticket_id)
    target = db.scalar(select(User).join(
        Membership, (Membership.batch_id == User.batch_id) & (Membership.user_id == User.id)
    ).where(User.batch_id == batch_id, User.id == body.assignee_id).with_for_update())
    if not target or not target.active or target.role != body.role:
        raise HTTPException(422, {"code": "INVALID_ASSIGNEE", "message": "负责人不可用或角色不匹配"})
    payload = {"ticket_id": ticket_id, **body.model_dump()}
    existing = _action(actor, db, "assign_ticket", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        return {"ticket_id": ticket.id, "status": ticket.status, "assignee_id": ticket.assigned_to, "row_version": ticket.row_version, "role": body.role, "duplicate": True}
    if ticket.row_version != body.expected_version:
        raise HTTPException(409, detail={"code": "TICKET_VERSION_CONFLICT", "message": "工单已更新，请刷新后重试"})
    if ticket.status not in {"pending", "assigned"}:
        raise HTTPException(409, detail={"code": "INVALID_TICKET_TRANSITION", "message": "只能分派待处理或已分派的工单"})
    ticket.assigned_to = body.assignee_id
    ticket.status = "assigned"
    ticket.row_version += 1
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == _operation(actor, "assign_ticket"), IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = ticket.id
    _ticket_event(db, ticket, actor, "assigned", from_status="pending", to_status="assigned",
                  details={"assignee_id": body.assignee_id, "role": body.role})
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="assign_ticket", resource_type="ticket", resource_id=ticket.id, result="succeeded", details={"assignee_id": body.assignee_id, "role": body.role})
    db.commit()
    return {"ticket_id": ticket.id, "status": ticket.status, "assignee_id": ticket.assigned_to, "row_version": ticket.row_version, "role": body.role, "duplicate": False}


@router.post("/batches/{batch_id}/tickets/{ticket_id}:transition", summary="推进工单状态并记录处理动作")
def transition_ticket(batch_id: UUID, ticket_id: str, body: TicketTransitionRequest, actor: Actor = Depends(require("ticket:process")), db: Session = Depends(get_db)) -> dict:
    ticket = ticket_for_update(db, actor, ticket_id)
    action_payload = {"ticket_id": ticket_id, **body.model_dump()}
    existing = _action(actor, db, "transition_ticket", body.action_id, action_payload)
    if existing and existing.resource_id != "pending":
        return {"ticket_id": ticket.id, "status": ticket.status, "row_version": ticket.row_version, "duplicate": True}
    if body.action == "close" and actor.user.role != "agent":
        raise HTTPException(403, {"code": "CLOSE_FORBIDDEN", "message": "只有负责客服可以关闭工单"})
    if body.action == "set_priority" and actor.user.role != "agent":
        raise HTTPException(403, {"code": "PRIORITY_CHANGE_FORBIDDEN", "message": "只有客服可以调整工单优先级"})
    if body.action == "set_priority" and body.priority is None:
        raise HTTPException(422, {"code": "PRIORITY_REQUIRED", "message": "调整优先级时必须提供新值"})
    if body.action == "close" and (not body.note or not body.evidence_refs):
        raise HTTPException(409, {"code": "CLOSURE_EVIDENCE_REQUIRED", "message": "关闭工单需要处理结论和反馈依据"})
    if ticket.row_version != body.expected_version:
        raise HTTPException(409, detail={"code": "TICKET_VERSION_CONFLICT", "message": "工单已更新，请刷新后重试"})
    transitions = {
        "accept": {"assigned": "in_progress"},
        "request_confirmation": {"in_progress": "awaiting_customer"},
        "return_to_progress": {"awaiting_customer": "in_progress"},
        "resolve": {"in_progress": "resolved"},
        "customer_confirm": {"awaiting_customer": "resolved"},
        "customer_object": {"awaiting_customer": "in_progress"},
        "close": {"resolved": "closed"},
        "set_priority": {status: status for status in ("pending", "assigned", "in_progress", "awaiting_customer", "resolved", "closed")},
        "note": {"pending": "pending", "assigned": "assigned", "in_progress": "in_progress", "awaiting_customer": "awaiting_customer", "resolved": "resolved", "closed": "closed"},
    }
    next_status = transitions[body.action].get(ticket.status)
    if next_status is None:
        raise HTTPException(409, detail={"code": "INVALID_TICKET_TRANSITION", "message": f"工单当前状态不能执行{body.action}"})
    previous_status = ticket.status
    previous_priority = ticket.priority
    if body.action == "set_priority":
        ticket.priority = body.priority
    ticket.status = next_status
    ticket.row_version += 1
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == _operation(actor, "transition_ticket"), IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = ticket.id
    _ticket_event(db, ticket, actor, f"ticket_{body.action}", from_status=previous_status,
                  to_status=next_status, note=body.note, evidence_refs=body.evidence_refs,
                  details={"previous_priority": previous_priority, "priority": ticket.priority} if body.action == "set_priority" else None)
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type=f"ticket_{body.action}", resource_type="ticket", resource_id=ticket.id, result="succeeded", details={"note": body.note, "evidence_refs": body.evidence_refs, "from_status": previous_status, "to_status": next_status, "previous_priority": previous_priority, "priority": ticket.priority})
    db.commit()
    return {"ticket_id": ticket.id, "status": ticket.status, "priority": ticket.priority, "row_version": ticket.row_version, "duplicate": False}


@router.post("/batches/{batch_id}/tickets/{ticket_id}:knowledge-candidate", status_code=201, summary="从已解决工单创建知识候选")
def create_ticket_knowledge_candidate(batch_id: UUID, ticket_id: str, body: TicketKnowledgeCandidateRequest,
                                      actor: Actor = Depends(current_actor), db: Session = Depends(get_db)) -> dict:
    if "ticket:process" not in actor.grants and "knowledge:publish" not in actor.grants:
        raise HTTPException(403, detail={"code": "FORBIDDEN", "message": "当前角色不能提交知识候选"})
    stmt = select(Ticket).where(Ticket.batch_id == batch_id, Ticket.id == ticket_id, ticket_filter(actor)).with_for_update()
    ticket = db.scalar(stmt)
    if not ticket:
        raise HTTPException(404, detail={"code": "TICKET_NOT_FOUND", "message": "工单不可用"})
    payload = {"ticket_id": ticket_id, **body.model_dump()}
    existing = _action(actor, db, "create_ticket_knowledge_candidate", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        version = db.get(KnowledgeVersion, (batch_id, existing.resource_id))
        if version:
            return {"document_id": version.document_id, "version": version.version, "status": version.status, "duplicate": True}
    if ticket.status not in {"resolved", "closed"}:
        raise HTTPException(409, {"code": "TICKET_NOT_RESOLVED", "message": "请先解决工单"})
    if db.scalar(select(KnowledgeVersion.id).where(
        KnowledgeVersion.batch_id == batch_id, KnowledgeVersion.source_ticket_id == ticket.id,
        KnowledgeVersion.status.in_(["draft", "published"]),
    )):
        raise HTTPException(409, {"code": "CANDIDATE_EXISTS", "message": "已提交过知识候选"})
    body_text = body.solution.strip()
    from app.db.models import Customer, Contact
    customer = db.get(Customer, (batch_id, ticket.customer_id))
    contact = db.get(Contact, (batch_id, ticket.contact_id))
    identifiers = [ticket.customer_id, ticket.contact_id, ticket.id, ticket.order_id,
                   customer and customer.name, contact and contact.display_name]
    if len(body_text) < 4 or any(i and i.casefold() in body_text.casefold() for i in identifiers) or re.search(
        r"TX-\d+|1\d{10}|@|https?://", body_text, re.I
    ):
        raise HTTPException(422, {"code": "REDACTION_REQUIRED", "message": "请移除客户、联系方式及订单标识"})
    document_id = f"KC-{uuid4().hex[:12]}"
    db.add(KnowledgeDocument(batch_id=batch_id, id=document_id, title="处理经验 · " + body_text[:24],
                             created_by=actor.user.id, tags=["工单经验"]))
    db.flush()
    version = KnowledgeVersion(
        batch_id=batch_id, id=f"{document_id}@1", document_id=document_id, version=1,
        product_id=None, visibility="internal", status="published", index_state="ready", index_profile="keyword",
        published_by=actor.user.id, published_at=actor.batch.clock_now, valid_from=actor.batch.clock_now,
        valid_to=None, body=body_text, category="case", source_type="ticket",
        source_ticket_id=ticket.id,
    )
    db.add(version)
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "create_ticket_knowledge_candidate"),
        IdempotencyRecord.key == body.action_id,
    ))
    if record:
        record.resource_id = version.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
           action_type="knowledge_candidate_created", resource_type="knowledge",
           resource_id=version.id, result="succeeded",
           details={"ticket_id": ticket.id, "status": "published"})
    db.commit()
    return {"document_id": document_id, "version": 1, "status": "published", "source_ticket_id": ticket.id, "duplicate": False}


@router.post("/batches/{batch_id}/workspace", summary="修改演示策略或推进模拟时间")
def update_workspace(batch_id: UUID, body: WorkspaceChange, actor: Actor = Depends(require("config:write")),
                     db: Session = Depends(get_db)) -> dict:
    batch = actor.batch
    db.refresh(batch, with_for_update=True)
    if batch.status != "active":
        raise HTTPException(409, {"code": "BATCH_CHANGED", "message": "批次已冻结，请刷新工作台"})
    previous = batch.policy
    if _action(actor, db, "workspace", body.action_id, body.model_dump(exclude_none=True)):
        return {"workspace": previous, "clock_now": batch.clock_now, "duplicate": True}
    if previous["version"] != body.expected_version:
        raise HTTPException(409, {"code": "POLICY_CHANGED", "message": "设置已更新，请刷新后重试"})
    changes = body.model_dump(exclude_none=True, exclude={"expected_version", "action_id", "advance_minutes"})
    from app.services.knowledge_reranker import configured
    runtime = resolve_models(db, batch_id, get_settings())
    if changes.get("rerank_enabled") and not configured(runtime):
        raise HTTPException(409, {"code": "RERANK_UNAVAILABLE", "message": "本地重排序模型未配置"})
    if changes.get("retrieval_mode") in ("vector", "hybrid") and runtime.embedding_mode != "local":
        raise HTTPException(409, {"code": "VECTOR_UNAVAILABLE", "message": "向量模型未配置"})
    before_options = effective_options(batch, runtime)
    policy, config = merge_options(batch, {**changes, "version": body.expected_version + 1})
    invalidated_reply_drafts = 0
    if changes.get("auto_paused") is True and not previous["auto_paused"]:
        pending_runs = db.scalars(select(AiRun).where(
            AiRun.batch_id == batch_id, AiRun.state == "waiting_review", AiRun.reply_draft.is_not(None),
        ).with_for_update()).all()
        for pending_run in pending_runs:
            pending_run.state = "invalidated"
            invalidated_reply_drafts += 1
    before = batch.clock_now
    now = before + timedelta(minutes=body.advance_minutes)
    config["clock_now"] = now.isoformat()
    batch.configuration = config
    record_revision(config, before_options, effective_options(batch, runtime), actor.user.id, policy["version"])
    if now > before:
        tickets = db.scalars(select(Ticket).where(
            Ticket.batch_id == batch_id, Ticket.source_type == "created",
            Ticket.status.not_in(["resolved", "closed"]), Ticket.sla_due_at > before,
            Ticket.sla_due_at <= now + timedelta(minutes=30),
        ).order_by(Ticket.id).with_for_update())
        for ticket in tickets:
            for kind, minutes in (("sla_warning", 30), ("sla_due", 0)):
                at = ticket.sla_due_at - timedelta(minutes=minutes)
                if before < at <= now:
                    _ticket_event(db, ticket, actor, kind, created_at=at,
                                  details={"assignee_id": ticket.assigned_to, "agent_id": ticket.agent_id})
                    db.flush()
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "workspace"), IdempotencyRecord.key == body.action_id))
    record.resource_id = str(policy["version"])
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="workspace",
           resource_type="batch", resource_id=str(batch_id), result="succeeded",
           details={"previous": previous, "new": policy, "minutes": body.advance_minutes,
                    "invalidated_reply_drafts": invalidated_reply_drafts})
    db.commit()
    return {"workspace": policy, "clock_now": now, "duplicate": False,
            "invalidated_reply_drafts": invalidated_reply_drafts}


def delivery_target(db, actor, message_id):
    message = db.get(Message, (actor.batch.id, message_id))
    if not message or message.direction != "outbound":
        raise HTTPException(404, {"code": "OUTBOUND_MESSAGE_NOT_FOUND", "message": "出站消息不存在"})
    conversation = conversation_for(db, actor, message.conversation_id, lock=True)
    db.refresh(message, with_for_update=True)
    if message.delivery_context:
        data = message.delivery_context
        run = db.get(AiRun, (actor.batch.id, data["run_id"]), with_for_update=True)
        current = bool(run and run.message_id == data["inbound_id"] and run.conversation_id == conversation.id
                       and run.reply_draft_version == data["draft_version"]
                       and memory.current(conversation, data, actor.batch.clock_now)
                       and memory.valid_identity(db, conversation))
        return conversation, message, run, current
    run = db.get(AiRun, (actor.batch.id, message.id.removesuffix("-AI"))) if message.id.endswith("-AI") else None
    if not message.id.endswith("-AI"):
        run_id = db.scalar(select(AuditLog.details["run_id"].astext).where(
            AuditLog.batch_id == actor.batch.id, AuditLog.resource_id == conversation.id,
            AuditLog.action_type == "send_reply", AuditLog.details["message_id"].astext == message.id,
        ))
        run = db.get(AiRun, (actor.batch.id, run_id)) if run_id else None
    latest = db.scalar(select(Message.id).where(
        Message.batch_id == actor.batch.id, Message.conversation_id == conversation.id,
    ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
    current = not (run and run.context_ref) and latest == message.id and conversation.status != "closed"
    return conversation, message, run, current


@router.post("/batches/{batch_id}/messages/{message_id}:retry", summary="核实发送失败后重试原消息")
def retry_delivery(batch_id: UUID, message_id: str, body: RetryDeliveryRequest,
                   actor: Actor = Depends(require("message:send")), db: Session = Depends(get_db)):
    from app.db.models import KnowledgeCitation, MessageKnowledgeRef
    conversation, message, run, current = delivery_target(db, actor, message_id)
    prior = _action(actor, db, "retry_delivery", body.action_id, {"message_id": message_id, **body.model_dump()})
    if prior and prior.resource_id == message.id:
        return {"message_id": message.id, "status": message.status, "duplicate": True}
    automatic = message.id.endswith("-AI")
    if (not current or conversation.current_message_version != body.conversation_version
            or body.expected_attempt != message.delivery_attempt or message.status != "failed"
            or (run and run.state != "failed")
            or (automatic and (not run or conversation.owner_mode != "ai"))
            or (not automatic and conversation.owner_mode not in {"human", "human_copilot", "pending_takeover"})):
        raise HTTPException(409, {"code": "RETRY_UNAVAILABLE", "message": "当前轮发送状态或接管状态已变化，请重新核对"})
    db.refresh(actor.batch, with_for_update={"read": True})
    if automatic and (actor.batch.policy["auto_paused"] or actor.batch.policy["suggest_only"]
            or run.intent not in actor.batch.policy["auto_intents"]):
        raise HTTPException(409, {"code": "AUTO_PAUSED", "message": "当前策略禁止重发自动回复"})
    refs = list(db.scalars(select(KnowledgeCitation).join(MessageKnowledgeRef).where(
        KnowledgeCitation.batch_id == batch_id, MessageKnowledgeRef.outbound_message_id == message.id)))
    source = db.scalar(select(Message).where(
        Message.batch_id == batch_id, Message.conversation_id == conversation.id,
        Message.direction == "inbound", (Message.ingested_at.is_(None) | Message.inbound_seq.is_not(None)),
    ).order_by(Message.inbound_seq.desc().nullslast(), Message.created_at.desc(), Message.id.desc()).limit(1))
    entities = citations.source_entities(db, source) if source else {}
    metadata = run.model_metadata or {} if run else {}
    execution = metadata.get("execution") or metadata.get("v2") or {}
    subjects=execution.get("subjects")
    if (not citations.eligible(db, actor.batch, refs, entities,subjects)
            or (automatic and run.intent == "spec" and run.route == "auto" and not refs)):
        raise HTTPException(409, {"code": "EVIDENCE_STALE", "message": "知识依据已失效，请重新核实"})
    check_inventory(db, batch_id, actor.batch, run)
    message.status = simulated_status(actor.batch)
    message.delivery_attempt += 1
    apply_delivery(conversation, message, run)
    memory.delivered(conversation, message, actor.batch.clock_now)
    key = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "retry_delivery"), IdempotencyRecord.key == body.action_id))
    key.resource_id = message.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor, action_type="retry_delivery",
           resource_type="message", resource_id=message.id, result="succeeded",
           details={"attempt": message.delivery_attempt, "status": message.status})
    db.commit()
    return {"message_id": message.id, "status": message.status, "duplicate": False,
            "attempt": message.delivery_attempt}


@router.post("/batches/{batch_id}/messages/{message_id}:receipt", summary="核对模拟渠道发送回执")
def delivery_receipt(batch_id: UUID, message_id: str, body: DeliveryReceiptRequest,
                     actor: Actor = Depends(require("message:send")), db: Session = Depends(get_db)) -> dict:
    conversation, message, run, current = delivery_target(db, actor, message_id)
    if message.delivery_attempt != body.expected_attempt:
        raise HTTPException(409, {"code": "STALE_ATTEMPT", "message": "回执与发送次数不匹配"})
    if message.status == "sent":
        return {"message_id": message.id, "status": message.status, "duplicate": True}
    if message.status not in {"unknown", "processing"}:
        raise HTTPException(409, detail={"code": "RECEIPT_NOT_PENDING", "message": "当前消息没有待核对的发送结果"})
    existing = _action(actor, db, "delivery_receipt", body.action_id,
                       {"message_id": message_id, **body.model_dump()})
    if existing and existing.resource_id != "pending":
        return {"message_id": message.id, "status": message.status, "duplicate": True}
    message.status = body.status
    if current:
        apply_delivery(conversation, message, run)
        memory.delivered(conversation, message, actor.batch.clock_now)
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, "delivery_receipt"),
        IdempotencyRecord.key == body.action_id,
    ))
    if record:
        record.resource_id = message.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
           action_type="delivery_receipt", resource_type="message", resource_id=message.id,
           result="succeeded", details={"attempt": message.delivery_attempt, "status": body.status, "external_message_id": body.external_message_id})
    db.commit()
    return {"message_id": message.id, "status": message.status, "duplicate": False}


def _notification_query(batch_id, actor):
    query = select(TicketEvent, Ticket).join(Ticket, (Ticket.batch_id == TicketEvent.batch_id)
        & (Ticket.id == TicketEvent.ticket_id)).where(
        Ticket.batch_id == batch_id, ticket_filter(actor),
        TicketEvent.event_type.in_(["sla_warning", "sla_due", "ticket_note"]),
    )
    if actor.user.role not in {"agent", "manager"}:
        query = query.where(TicketEvent.details["assignee_id"].astext == actor.user.id)
    return query


def _notification_ack(actor):
    return select(AuditLog.id).where(
        AuditLog.batch_id == actor.batch.id, AuditLog.actor_id == actor.user.id,
        AuditLog.action_type == "notification_acknowledged",
        AuditLog.resource_type == "notification", AuditLog.resource_id == TicketEvent.id,
        AuditLog.result == "succeeded",
    ).correlate(TicketEvent).exists()


@router.get("/batches/{batch_id}/notifications", summary="授权范围内的工单提醒与个人已读状态")
def notifications(batch_id: UUID, actor: Actor = Depends(require("ticket:read")), db: Session = Depends(get_db)):
    acknowledged = _notification_ack(actor)
    query = _notification_query(batch_id, actor).add_columns(acknowledged.label("acknowledged"))
    unread = db.scalar(select(func.count()).select_from(
        query.where(~acknowledged).subquery())) or 0
    return {"unread_count": unread, "items": [
        {"id": event.id, "ticket_id": ticket.id, "title": ticket.title,
         "kind": event.event_type, "at": event.created_at, "status": ticket.status,
         "acknowledged": read}
        for event, ticket, read in db.execute(query.order_by(
            acknowledged, TicketEvent.created_at.desc(), TicketEvent.id).limit(100))]}


@router.post("/batches/{batch_id}/notifications/{notification_id}:ack", summary="确认本人已查看提醒，不改变工单状态")
def acknowledge_notification(batch_id: UUID, notification_id: str, body: NotificationAckRequest,
                             actor: Actor = Depends(require("ticket:read")), db: Session = Depends(get_db)):
    row = db.execute(_notification_query(batch_id, actor).where(
        TicketEvent.id == notification_id).with_for_update(of=TicketEvent)).first()
    if row is None:
        raise HTTPException(404, {"code": "NOTIFICATION_NOT_FOUND", "message": "提醒不可用"})
    event, ticket = row
    existing = _action(actor, db, "acknowledge_notification", body.action_id, {"notification_id": notification_id})
    read = db.scalar(select(_notification_ack(actor)).where(TicketEvent.batch_id == batch_id,
                                                           TicketEvent.id == notification_id))
    if not read:
        _audit(db, batch_id=batch_id, action_id=body.action_id, actor=actor,
               action_type="notification_acknowledged", resource_type="notification",
               resource_id=notification_id, result="succeeded", details={"ticket_id": ticket.id})
    if not existing:
        record = db.scalar(select(IdempotencyRecord).where(
            IdempotencyRecord.operation == _operation(actor, "acknowledge_notification"),
            IdempotencyRecord.key == body.action_id))
        record.resource_id = notification_id
    db.commit()
    return {"id": notification_id, "ticket_id": ticket.id, "acknowledged": True, "duplicate": bool(read)}
