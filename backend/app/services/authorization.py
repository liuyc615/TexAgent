from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, true
from sqlalchemy.orm import Session

from app.db.models import AuditLog, Conversation, KnowledgeVersion, Ticket
from app.dependencies.auth import Actor
from app.services.agent_workflow import run_response


def conversation_filter(actor: Actor):
    # One shared queue per batch. A takeover removes the conversation from other agents' queues.
    if actor.user.role == "manager":
        return true()
    actor.require("conversation:read")
    return Conversation.assignee_id.is_(None) | (Conversation.assignee_id == actor.user.id)


def conversation_for(db: Session, actor: Actor, conversation_id: str, *, lock=False) -> Conversation:
    stmt = select(Conversation).where(
        Conversation.batch_id == actor.batch.id, Conversation.id == conversation_id,
        conversation_filter(actor),
    )
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if not row:
        raise HTTPException(404, {"code": "CONVERSATION_NOT_FOUND", "message": "会话不可用"})
    return row


def ticket_filter(actor: Actor):
    if actor.user.role == "manager":
        return true()
    if actor.user.role == "agent":
        return Ticket.agent_id == actor.user.id
    return Ticket.assigned_to == actor.user.id


def ticket_for_update(db: Session, actor: Actor, ticket_id: str) -> Ticket:
    row = db.scalar(select(Ticket).where(
        Ticket.batch_id == actor.batch.id, Ticket.id == ticket_id, ticket_filter(actor),
    ).with_for_update())
    if not row:
        raise HTTPException(404, {"code": "TICKET_NOT_FOUND", "message": "工单不可用"})
    return row


def knowledge_filter(actor: Actor):
    clock = actor.batch.clock_now
    visible = (
        (KnowledgeVersion.status == "published") & (KnowledgeVersion.valid_from <= clock)
        & (KnowledgeVersion.valid_to.is_(None) | (KnowledgeVersion.valid_to >= clock))
    )
    if "knowledge:internal" not in actor.grants:
        visible &= KnowledgeVersion.visibility == "public"
    elif actor.user.role != "manager":
        visible &= (KnowledgeVersion.visibility == "public") | KnowledgeVersion.allowed_roles.contains([actor.user.role])
    return visible


def visible_run(actor: Actor, run):
    if run is None:
        return None
    data = run_response(run)
    if "cost:read" not in actor.grants:
        for key in ("estimated_cost_cny", "legacy_estimated_cost_usd", "currency", "input_tokens", "output_tokens"):
            data.pop(key, None)
        data["model_metadata"] = {"copilot_mode": bool((run.model_metadata or {}).get("copilot_mode"))}
    if "knowledge:internal" not in actor.grants:
        data.pop("staff_evidence_refs", None)
    return data


def trace_summary(actor: Actor, value):
    if "cost:read" in actor.grants:
        return value
    if isinstance(value, list):
        return [trace_summary(actor, item) for item in value]
    if isinstance(value, dict):
        if value.get("visibility") == "internal" and "knowledge:internal" not in actor.grants:
            return {"visibility": "internal", "redacted": True}
        return {k: trace_summary(actor, v) for k, v in value.items()
                if k not in {"model_call", "model_metadata", "currency"}
                and not any(term in k for term in ("cost", "price", "token"))}
    return value


def record(db: Session, actor: Actor, action: str, resource: str, target: str, details=None):
    db.add(AuditLog(
        batch_id=actor.batch.id, action_id=str(uuid4()), actor_id=actor.user.id,
        actor_role=actor.user.role, action_type=action, resource_type=resource,
        resource_id=target, result="succeeded", details=details or {},
    ))
