import hashlib
import json
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AiRun, AuditLog, Conversation, DemoBatch, IdempotencyRecord, Message, Ticket
from app.db.session import get_db
from app.schemas import ActionConfirmRequest, TakeoverRequest, TicketAssignRequest, TicketConfirmRequest

router = APIRouter(tags=["Human workflow"])


def _batch(db: Session, batch_id: UUID) -> DemoBatch:
    batch = db.get(DemoBatch, batch_id)
    if batch is None:
        raise HTTPException(404, detail={"code": "BATCH_NOT_FOUND", "message": "演示批次不存在"})
    return batch


def _conversation(db: Session, batch_id: UUID, conversation_id: str) -> Conversation:
    conversation = db.get(Conversation, (batch_id, conversation_id))
    if conversation is None:
        raise HTTPException(404, detail={"code": "CONVERSATION_NOT_FOUND", "message": "会话不存在"})
    return conversation


def _require_agent(demo_role: str) -> None:
    if demo_role != "agent":
        raise HTTPException(403, detail={"code": "ROLE_FORBIDDEN", "message": "当前演示角色没有客服写操作权限"})


def _action(db: Session, operation: str, action_id: str, payload: dict[str, object]) -> IdempotencyRecord | None:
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
    actor_role: str,
    action_type: str,
    resource_type: str,
    resource_id: str,
    result: str,
    details: dict[str, object] | None = None,
) -> None:
    actor_id = {"agent": "CS-01", "manager": "MG-01", "quality": "QA-01", "sales": "SL-01", "planner": "PL-01"}.get(actor_role, actor_role)
    db.add(AuditLog(
        batch_id=batch_id,
        action_id=action_id,
        actor_id=actor_id,
        actor_role=actor_role,
        action_type=action_type,
        resource_type=resource_type,
        resource_id=resource_id,
        result=result,
        details=details or {},
    ))


@router.post("/batches/{batch_id}/conversations/{conversation_id}/takeover", summary="客服接管会话")
def takeover(batch_id: UUID, conversation_id: str, body: TakeoverRequest, demo_role: str = Header(default="agent", alias="X-Demo-Role"), db: Session = Depends(get_db)) -> dict:
    _require_agent(demo_role)
    _batch(db, batch_id)
    conversation = _conversation(db, batch_id, conversation_id)
    if conversation.current_message_version != body.expected_version:
        raise HTTPException(409, detail={"code": "TAKEOVER_CONFLICT", "message": "会话版本已变化，请刷新后重试"})
    action_payload = body.model_dump()
    existing = _action(db, "takeover", body.action_id, action_payload)
    if existing and existing.resource_id != "pending":
        return {"conversation_id": conversation.id, "owner_mode": "human", "status": "agent_processing", "current_message_version": conversation.current_message_version, "duplicate": True}
    conversation.owner_mode = "human"
    conversation.status = "agent_processing"
    conversation.assignee_id = body.assignee_id
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == "takeover", IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = conversation.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor_role=demo_role, action_type="takeover", resource_type="conversation", resource_id=conversation.id, result="succeeded", details={"reason": body.reason, "expected_version": body.expected_version})
    db.commit()
    return {"conversation_id": conversation.id, "owner_mode": conversation.owner_mode, "status": conversation.status, "assignee_id": conversation.assignee_id, "current_message_version": conversation.current_message_version, "duplicate": False}


@router.post("/batches/{batch_id}/runs/{run_id}:send", status_code=202, summary="客服确认发送回复草稿")
def send_reply(batch_id: UUID, run_id: str, body: ActionConfirmRequest, demo_role: str = Header(default="agent", alias="X-Demo-Role"), db: Session = Depends(get_db)) -> dict:
    _require_agent(demo_role)
    batch = _batch(db, batch_id)
    run = db.get(AiRun, (batch_id, run_id))
    if run is None:
        raise HTTPException(404, detail={"code": "AI_RUN_NOT_FOUND", "message": "AI 运行记录不存在"})
    conversation = _conversation(db, batch_id, run.conversation_id)
    if not body.confirm:
        raise HTTPException(400, detail={"code": "CONFIRM_REQUIRED", "message": "发送前必须明确确认"})
    prior_action = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == "send_reply", IdempotencyRecord.key == body.action_id))
    if prior_action is not None and prior_action.resource_id != "pending":
        return {"outbound_message_id": prior_action.resource_id, "outbound_status": "sent", "duplicate": True, "run_id": run_id, "current_message_version": conversation.current_message_version}
    if body.conversation_version is not None and conversation.current_message_version != body.conversation_version:
        raise HTTPException(409, detail={"code": "STALE_CONVERSATION", "message": "会话已更新，请刷新草稿"})
    content = body.body or run.reply_draft
    if not content:
        raise HTTPException(409, detail={"code": "DRAFT_EMPTY", "message": "没有可发送的回复草稿"})
    payload = {"run_id": run_id, **body.model_dump()}
    existing = _action(db, "send_reply", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        return {"outbound_message_id": existing.resource_id, "outbound_status": "sent", "duplicate": True, "run_id": run_id, "current_message_version": conversation.current_message_version}
    message_id = f"MSG-{uuid4().hex[:12]}"
    db.add(Message(batch_id=batch_id, id=message_id, conversation_id=conversation.id, channel=conversation.channel, channel_account=conversation.channel_account, source_message_id=body.action_id, direction="outbound", status="sent", content=content, attachment_refs=[], created_at=batch.initial_time))
    conversation.owner_mode = "human"
    conversation.status = "waiting_customer"
    run.reply_draft = None
    run.state = "succeeded"
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == "send_reply", IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = message_id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor_role=demo_role, action_type="send_reply", resource_type="conversation", resource_id=conversation.id, result="succeeded", details={"run_id": run_id, "message_id": message_id})
    db.commit()
    return {"outbound_message_id": message_id, "outbound_status": "sent", "duplicate": False, "run_id": run_id, "current_message_version": conversation.current_message_version}


@router.post("/batches/{batch_id}/conversations/{conversation_id}/tickets:confirm", status_code=201, summary="客服确认创建工单")
def confirm_ticket(batch_id: UUID, conversation_id: str, body: TicketConfirmRequest, response: Response, demo_role: str = Header(default="agent", alias="X-Demo-Role"), db: Session = Depends(get_db)) -> dict:
    _require_agent(demo_role)
    batch = _batch(db, batch_id)
    conversation = _conversation(db, batch_id, conversation_id)
    if not body.confirm:
        raise HTTPException(400, detail={"code": "CONFIRM_REQUIRED", "message": "建单前必须明确确认"})
    if not conversation.customer_id or not conversation.contact_id:
        raise HTTPException(409, detail={"code": "CUSTOMER_CONTEXT_REQUIRED", "message": "缺少客户上下文，无法建单"})
    payload = {"conversation_id": conversation_id, **body.model_dump()}
    existing = _action(db, "confirm_ticket", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        response.status_code = status.HTTP_200_OK
        ticket = db.get(Ticket, (batch_id, existing.resource_id))
        if ticket:
            return {"ticket_id": ticket.id, "status": ticket.status, "priority": ticket.priority, "assignee_id": ticket.assigned_to, "sla_due_at": ticket.sla_due_at, "created_action_id": body.action_id, "duplicate": True}
    latest_message = db.scalar(select(Message).where(Message.batch_id == batch_id, Message.conversation_id == conversation_id, Message.direction == "inbound").order_by(Message.created_at.desc()).limit(1))
    latest_run = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.conversation_id == conversation_id).order_by(AiRun.created_at.desc()).limit(1))
    order_id = body.order_id or (latest_run.entities.get("order_id") if latest_run else None)
    ticket = Ticket(batch_id=batch_id, id=f"TK-{uuid4().hex[:10].upper()}", conversation_id=conversation.id, message_id=latest_message.id if latest_message else "", customer_id=conversation.customer_id, contact_id=conversation.contact_id, order_id=order_id, channel=conversation.channel, customer_text=body.customer_text or (latest_message.content if latest_message else ""), agent_id=conversation.assignee_id or "CS-01", priority=body.priority, status="pending", assigned_to=None, sla_due_at=batch.initial_time + timedelta(hours=24), created_at=batch.initial_time, source_type="created")
    db.add(ticket)
    conversation.owner_mode = "human"
    conversation.status = "agent_processing"
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == "confirm_ticket", IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = ticket.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor_role=demo_role, action_type="confirm_ticket", resource_type="ticket", resource_id=ticket.id, result="succeeded", details={"priority": body.priority})
    db.commit()
    return {"ticket_id": ticket.id, "status": ticket.status, "priority": ticket.priority, "assignee_id": ticket.assigned_to, "sla_due_at": ticket.sla_due_at, "created_action_id": body.action_id, "duplicate": False}


@router.post("/batches/{batch_id}/tickets/{ticket_id}:assign", summary="分派工单")
def assign_ticket(batch_id: UUID, ticket_id: str, body: TicketAssignRequest, demo_role: str = Header(default="agent", alias="X-Demo-Role"), db: Session = Depends(get_db)) -> dict:
    _require_agent(demo_role)
    _batch(db, batch_id)
    ticket = db.get(Ticket, (batch_id, ticket_id))
    if ticket is None:
        raise HTTPException(404, detail={"code": "TICKET_NOT_FOUND", "message": "工单不存在"})
    payload = {"ticket_id": ticket_id, **body.model_dump()}
    existing = _action(db, "assign_ticket", body.action_id, payload)
    if existing and existing.resource_id != "pending":
        return {"ticket_id": ticket.id, "status": ticket.status, "assignee_id": ticket.assigned_to, "role": body.role, "duplicate": True}
    ticket.assigned_to = body.assignee_id
    ticket.status = "assigned"
    record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.operation == "assign_ticket", IdempotencyRecord.key == body.action_id))
    if record:
        record.resource_id = ticket.id
    _audit(db, batch_id=batch_id, action_id=body.action_id, actor_role=demo_role, action_type="assign_ticket", resource_type="ticket", resource_id=ticket.id, result="succeeded", details={"assignee_id": body.assignee_id, "role": body.role})
    db.commit()
    return {"ticket_id": ticket.id, "status": ticket.status, "assignee_id": ticket.assigned_to, "role": body.role, "duplicate": False}
