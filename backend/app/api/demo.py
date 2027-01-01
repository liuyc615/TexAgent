import hashlib
import re
import time
from datetime import UTC, datetime, timedelta
from app.services import conversation_memory as memory
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    AiRun, Contact, ContactIdentity, Conversation, Customer, CustomerFeedback, CustomerFollowup, CustomerOrder, DemoBatch, Membership, User,
    InventorySnapshot, KnowledgeDocument, KnowledgeVersion, KnowledgeChunk,
    Message, Product, Ticket, TicketDraft, TicketDraftVersion, TicketEvent, IdempotencyRecord,
)
from app.db.session import get_db
from app.schemas import StrictRequest, CreateBatchRequest, IngestMessageRequest, KnowledgeSearchRequest
from app.services.demo_batches import batch_response, create_batch
from app.services.agent_workflow import run_message
from app.dependencies.auth import Actor, current_actor, require
from app.services.authorization import conversation_filter, conversation_for, knowledge_filter, ticket_filter, visible_run, record
from app.core.config import get_settings
from app.services.model_library import resolve_models
from app.schemas import KnowledgeDocumentListResponse, KnowledgeSearchResponse
from app.services.knowledge_search import search
from app.services.ai_options import model_settings, default_retrieval
from app.services.knowledge_reranker import configured
from app.services.embeddings import local_encoder
from app.services.specifications import supported, requested, TERMS
from app.services.citations import source_entities, timeline_refs
from app.api.knowledge_management import metadata
from typing import Literal

router = APIRouter(tags=["Demo data"])


def page_bounds(page: int, page_size: int) -> tuple[int, int]:
    if page < 1 or page_size < 1 or page_size > 100:
        raise HTTPException(422, detail={"code": "INVALID_PAGINATION", "message": "分页参数无效"})
    return (page - 1) * page_size, page_size


@router.post("/demo-batches", status_code=201, summary="创建隔离的模拟数据批次")
def post_batch(
    body: CreateBatchRequest,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=200),
    actor: Actor = Depends(current_actor), db: Session = Depends(get_db),
) -> dict:
    evaluation = body.purpose == "evaluation" and not actor.account.password_hash and actor.user.role == "agent"
    if not evaluation:
        actor.require("batch:create")
    batch, duplicate = create_batch(db, body, f"{actor.account.id}:{idempotency_key}",
                                    creator=actor.user.id, commit=False)
    if not duplicate:
        user_id = actor.user.id
        if not evaluation and db.get(User, (batch.id, user_id)) is None:
            db.add(User(batch_id=batch.id, id=user_id, display_name=actor.user.display_name,
                        role=actor.user.role, system_access=actor.user.system_access))
            db.flush()
        db.add(Membership(account_id=actor.account.id, batch_id=batch.id, user_id=user_id))
        db.commit()
    return {**batch_response(batch), "duplicate": duplicate}


class RestartDemo(StrictRequest):
    source_id: UUID
    action_id: UUID


@router.post("/demo-batches/restart", summary="冻结当前演示并从基准数据重开")
def restart_demo(body: RestartDemo, actor: Actor = Depends(require("batch:restart")),
                 db: Session = Depends(get_db)):
    # Scope the replay check to the caller and their current workspace.
    source = db.scalar(select(DemoBatch).join(Membership, Membership.batch_id == DemoBatch.id).where(
        DemoBatch.id == body.source_id, Membership.account_id == actor.account.id,
        DemoBatch.purpose == "demo", DemoBatch.is_synthetic,
    ).with_for_update(of=DemoBatch).execution_options(populate_existing=True))
    key = f"restart:{actor.account.id}:{body.source_id}:{body.action_id}"
    if source and source.status == "frozen" and source.configuration.get("restart_key") == key:
        return {"batch_id": source.configuration["next_demo"], "duplicate": True}
    if not source or source.id != actor.batch.id or source.status != "active":
        raise HTTPException(409, {"code": "BATCH_CHANGED", "message": "批次已变化，请刷新页面"})
    fresh, duplicate = create_batch(db, CreateBatchRequest(
        template_id=source.template_id, purpose="demo", mode="mock",
    ), key, creator=actor.user.id, commit=False)
    if duplicate:
        raise HTTPException(409, {"code": "BATCH_CHANGED", "message": "请刷新当前批次"})
    members = db.execute(select(Membership.account_id, User).join(
        User, (User.batch_id == Membership.batch_id) & (User.id == Membership.user_id)
    ).where(Membership.batch_id == source.id).with_for_update()).all()
    links = []
    for account_id, old in members:
        user = db.get(User, (fresh.id, old.id))
        if user is None:
            user = User(batch_id=fresh.id, id=old.id)
            db.add(user)
        user.role, user.display_name = old.role, old.display_name
        user.active, user.system_access = old.active, old.system_access
        links.append(Membership(account_id=account_id, batch_id=fresh.id, user_id=old.id))
    db.flush()
    db.add_all(links)
    fresh.configuration = {**fresh.configuration, "previous_demo": str(source.id)}
    source.status = "frozen"
    source.configuration = {**source.configuration, "next_demo": str(fresh.id), "restart_key": key}
    record(db, actor, "demo_restarted", "batch", str(source.id), {"next_batch_id": str(fresh.id)})
    db.commit()
    return {"batch_id": fresh.id, "duplicate": False}


@router.post("/demo-batches/{batch_id}/freeze", summary="冻结演示批次")
def freeze_demo(batch_id: UUID, idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=200),
                actor: Actor = Depends(require("batch:restart")), db: Session = Depends(get_db)):
    source = db.scalar(select(DemoBatch).join(Membership, Membership.batch_id == DemoBatch.id).where(
        DemoBatch.id == batch_id, Membership.account_id == actor.account.id,
        DemoBatch.purpose == "demo", DemoBatch.is_synthetic,
    ).with_for_update(of=DemoBatch))
    if source is None:
        raise HTTPException(404, {"code": "BATCH_NOT_FOUND", "message": "批次不存在或不可访问"})
    operation = f"freeze_demo:{actor.account.id}:{batch_id}"
    request_hash = hashlib.sha256(str(batch_id).encode()).hexdigest()
    existing = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == operation, IdempotencyRecord.key == idempotency_key,
    ))
    if existing:
        if existing.request_hash != request_hash:
            raise HTTPException(409, {"code": "IDEMPOTENCY_KEY_REUSED", "message": "幂等键已用于不同请求"})
        if source.status == "frozen":
            return {**batch_response(source), "duplicate": True}
        raise HTTPException(409, {"code": "BATCH_CHANGED", "message": "批次状态已变化，请刷新页面"})
    if source.id != actor.batch.id or source.status != "active":
        raise HTTPException(409, {"code": "BATCH_CHANGED", "message": "当前批次已变化，请刷新页面"})
    source.status = "frozen"
    db.add(IdempotencyRecord(operation=operation, key=idempotency_key,
                             request_hash=request_hash, resource_id=str(source.id)))
    record(db, actor, "demo_frozen", "batch", str(source.id), {})
    db.commit()
    return {**batch_response(source), "duplicate": False}


@router.get("/demo-batches/history", summary="查看已冻结演示批次的费用")
def demo_history(actor: Actor = Depends(require("cost:read")), db: Session = Depends(get_db)):
    rows = db.execute(select(DemoBatch.id, DemoBatch.created_at,
        func.coalesce(func.sum(AiRun.estimated_cost_cny), 0),
        func.coalesce(func.sum(AiRun.estimated_cost), 0),
    ).join(Membership, Membership.batch_id == DemoBatch.id)
        .outerjoin(AiRun, AiRun.batch_id == DemoBatch.id)
        .where(Membership.account_id == actor.account.id, DemoBatch.purpose == "demo",
               DemoBatch.status == "frozen").group_by(DemoBatch.id).order_by(DemoBatch.created_at.desc()))
    return {"items": [{"batch_id": bid, "created_at": created, "estimated_cost_cny": cny,
                       "legacy_estimated_cost_usd": usd} for bid, created, cny, usd in rows]}


@router.get("/demo-batches/current", summary="获取当前账号的默认业务批次")
def current_batch(actor: Actor = Depends(current_actor)) -> dict:
    return batch_response(actor.batch)


@router.get("/batches/{batch_id}/customers/{customer_id}", summary="查询客户 360 档案")
def customer_profile(batch_id: UUID, customer_id: str, actor: Actor = Depends(require("conversation:read")),
                     db: Session = Depends(get_db)) -> dict:
    customer = db.get(Customer, (batch_id, customer_id))
    if customer is None:
        raise HTTPException(404, {"code": "CUSTOMER_NOT_FOUND", "message": "客户档案不可用"})
    contacts = db.scalars(select(Contact).where(Contact.batch_id == batch_id, Contact.customer_id == customer_id)).all()
    followups = db.scalars(select(CustomerFollowup).where(
        CustomerFollowup.batch_id == batch_id, CustomerFollowup.customer_id == customer_id,
    ).order_by(CustomerFollowup.created_at.desc()).limit(100)).all()
    conversations = db.scalars(select(Conversation).where(
        Conversation.batch_id == batch_id, Conversation.customer_id == customer_id, conversation_filter(actor),
    ).order_by(Conversation.last_message_at.desc()).limit(100)).all()
    orders = db.scalars(select(CustomerOrder).where(
        CustomerOrder.batch_id == batch_id, CustomerOrder.customer_id == customer_id,
    ).order_by(CustomerOrder.id).limit(100)).all()
    tickets = db.scalars(select(Ticket).where(
        Ticket.batch_id == batch_id, Ticket.customer_id == customer_id, ticket_filter(actor),
    ).order_by(Ticket.created_at.desc()).limit(100)).all()
    if actor.user.role != "manager" and not conversations and not tickets:
        raise HTTPException(404, {"code": "CUSTOMER_NOT_FOUND", "message": "客户档案不可用"})
    conversation_ids = [item.id for item in conversations]
    message_counts = db.execute(select(
        Message.conversation_id, func.count(Message.id),
    ).where(Message.batch_id == batch_id, Message.conversation_id.in_(conversation_ids),
            Message.direction == "inbound").group_by(Message.conversation_id)).all() if conversation_ids else []
    issue_counts = db.execute(select(AiRun.intent, func.count()).where(
        AiRun.batch_id == batch_id, AiRun.conversation_id.in_(conversation_ids),
    ).group_by(AiRun.intent).order_by(func.count().desc()).limit(10)).all() if conversation_ids else []
    feedbacks = db.scalars(select(CustomerFeedback).where(
        CustomerFeedback.batch_id == batch_id, CustomerFeedback.conversation_id.in_(conversation_ids),
    ).order_by(CustomerFeedback.updated_at.desc())).all() if conversation_ids else []
    order_totals = db.execute(select(
        func.count(CustomerOrder.id), func.coalesce(func.sum(CustomerOrder.quantity_m), 0),
    ).where(
        CustomerOrder.batch_id == batch_id, CustomerOrder.customer_id == customer_id,
    )).one()
    open_tickets = [item for item in tickets if item.status not in {"resolved", "closed"}]
    overdue_tickets = [item for item in open_tickets if item.sla_due_at < actor.batch.clock_now]
    return {
        "customer_id": customer.id, "name": customer.name, "tier": customer.tier,
        "service_tags": customer.service_tags, "row_version": customer.row_version,
        "contacts": [{"contact_id": item.id, "display_name": item.display_name,
                      "identities": [{"channel": identity.channel, "channel_account": identity.account}
                                     for identity in db.scalars(select(ContactIdentity).where(
                                         ContactIdentity.batch_id == batch_id,
                                         ContactIdentity.contact_id == item.id,
                                     ).order_by(ContactIdentity.channel, ContactIdentity.account)).all()]}
                     for item in contacts],
        "followups": [{"followup_id": item.id, "actor_id": item.actor_id, "actor_role": item.actor_role,
                       "content": item.content, "created_at": item.created_at} for item in followups],
        "conversations": [{"conversation_id": item.id, "status": item.status, "last_message_at": item.last_message_at} for item in conversations],
        "orders": [{"order_id": item.id, "product_id": item.product_id, "color_code": item.color_code,
                    "quantity_m": item.quantity_m, "stage": item.stage} for item in orders],
        "tickets": [{"ticket_id": item.id, "title": item.title, "status": item.status,
                     "priority": item.priority, "sla_due_at": item.sla_due_at} for item in tickets],
        "feedbacks": [{"conversation_id": item.conversation_id, "rating": item.rating,
                       "customer_quote": item.customer_quote, "row_version": item.row_version,
                       "updated_at": item.updated_at} for item in feedbacks],
        "service_summary": {
            "conversation_count": len(conversations),
            "repeat_consultation_count": sum(1 for _, count in message_counts if count > 1),
            "order_count": order_totals[0], "order_quantity_m": float(order_totals[1]),
            "open_ticket_count": len(open_tickets), "overdue_ticket_count": len(overdue_tickets),
            "issue_counts": [{"intent": intent, "count": count} for intent, count in issue_counts],
            "satisfaction_average": round(sum(item.rating for item in feedbacks) / len(feedbacks), 2) if feedbacks else None,
            "satisfaction_count": len(feedbacks),
            "transaction_amount_cny": None,
            "transaction_amount_unavailable_reason": "订单未包含成交金额字段",
        },
    }


@router.get("/batches/{batch_id}/conversations", summary="分页查询会话")
def conversations(
    batch_id: UUID, status_filter: str | None = Query(default=None, alias="status"),
    owner_mode: str | None = None, page: int = 1, page_size: int = 20,
    actor: Actor = Depends(require("conversation:read")), db: Session = Depends(get_db),
) -> dict:
    offset, limit = page_bounds(page, page_size)
    stmt = select(Conversation).where(Conversation.batch_id == batch_id, conversation_filter(actor))
    if status_filter:
        stmt = stmt.where(Conversation.status == status_filter)
    if owner_mode:
        stmt = stmt.where(Conversation.owner_mode == owner_mode)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(Conversation.last_message_at.desc(), Conversation.id).offset(offset).limit(limit)).all()
    return {"items": [{"conversation_id": r.id, "customer_id": r.customer_id, "status": r.status,
        "owner_mode": r.owner_mode, "assignee_id": r.assignee_id, "current_message_version": r.current_message_version, "pending_context": {},
        "channel": r.channel, "channel_account": r.channel_account, "last_message_at": r.last_message_at} for r in rows],
        "page": page, "page_size": page_size, "total": total}


@router.get("/batches/{batch_id}/conversations/{conversation_id}", summary="查询会话详情")
def conversation_detail(batch_id: UUID, conversation_id: str, actor: Actor = Depends(require("conversation:read")), db: Session = Depends(get_db)) -> dict:
    row = conversation_for(db, actor, conversation_id)
    latest_run = db.scalar(select(AiRun).join(Message, (Message.batch_id == AiRun.batch_id) & (Message.id == AiRun.message_id)).where(AiRun.batch_id == batch_id, AiRun.conversation_id == conversation_id).order_by(Message.inbound_seq.desc().nullslast(), AiRun.created_at.desc()).limit(1))
    memory_state = memory.view(db, row, actor.batch.clock_now, latest_run)
    return {
        "conversation_id": row.id,
        "customer_id": row.customer_id,
        "status": row.status,
        "owner_mode": row.owner_mode,
        "assignee_id": row.assignee_id,
        "current_message_version": row.current_message_version,
        "pending_context": memory_state["active"] if memory_state["active"].get("status") == "waiting_clarification" else {},
        "memory": memory_state,
        "latest_run_id": latest_run.id if latest_run else None,
        "channel": row.channel,
        "channel_account": row.channel_account,
        "last_message_at": row.last_message_at,
        "latest_run": visible_run(actor, latest_run) if latest_run else None,
    }


@router.get("/batches/{batch_id}/conversations/{conversation_id}/messages", summary="查询消息时间线")
def conversation_messages(batch_id: UUID, conversation_id: str, page: int = 1, page_size: int = 100, actor: Actor = Depends(require("conversation:read")), db: Session = Depends(get_db)) -> dict:
    offset, limit = page_bounds(page, page_size)
    conversation_for(db, actor, conversation_id)
    stmt = select(Message).where(Message.batch_id == batch_id, Message.conversation_id == conversation_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(Message.created_at.asc(), Message.id.asc()).offset(offset).limit(limit)).all()
    outbound_ids = [row.id for row in rows if row.direction == "outbound"]
    refs = timeline_refs(db, actor.batch, outbound_ids)
    inbound_ids = [row.id for row in rows if row.direction == "inbound"]
    traces = {}
    if inbound_ids and "trace:read" in actor.grants:
        runs = db.execute(select(
            AiRun.message_id, AiRun.id.label("run_id"), AiRun.trace_id, AiRun.route, AiRun.state, AiRun.duration_ms,
        ).where(
            AiRun.batch_id == batch_id, AiRun.conversation_id == conversation_id, AiRun.message_id.in_(inbound_ids),
        )).mappings()
        traces = {run["message_id"]: dict(run) for run in runs}
    return {
        "items": [{
            "message_id": r.id, "inbound_seq": r.inbound_seq, "archived": bool(r.ingested_at and not r.inbound_seq), "direction": r.direction, "status": r.status, "content": r.content,
            "created_at": r.created_at, "automated": r.direction == "outbound" and r.id.endswith("-AI"),
            "trace": traces.get(r.id), "citations": refs[r.id],
            "evidence_refs": r.evidence_refs, "delivery_attempt": r.delivery_attempt,
        } for r in rows],
        "page": page, "page_size": page_size, "total": total,
    }


@router.get("/batches/{batch_id}/conversations/{conversation_id}/context", summary="查询会话业务上下文")
def conversation_context(batch_id: UUID, conversation_id: str, actor: Actor = Depends(require("conversation:read")), db: Session = Depends(get_db)) -> dict:
    conv = conversation_for(db, actor, conversation_id)
    contact = db.get(Contact, (batch_id, conv.contact_id)) if conv.contact_id else None
    customer = db.get(Customer, (batch_id, conv.customer_id)) if conv.customer_id else None
    orders = db.execute(select(CustomerOrder, Product).join(Product, (Product.batch_id == CustomerOrder.batch_id) & (Product.id == CustomerOrder.product_id)).where(CustomerOrder.batch_id == batch_id, CustomerOrder.customer_id == conv.customer_id)).all()
    latest_run = db.scalar(select(AiRun).join(Message, (Message.batch_id == AiRun.batch_id) & (Message.id == AiRun.message_id)).where(AiRun.batch_id == batch_id, AiRun.conversation_id == conversation_id).order_by(Message.inbound_seq.desc().nullslast(), AiRun.created_at.desc()).limit(1))
    draft = db.scalar(select(TicketDraft).where(
        TicketDraft.batch_id == batch_id, TicketDraft.conversation_id == conversation_id, TicketDraft.status == "draft",
    ).order_by(TicketDraft.updated_at.desc()).limit(1))
    draft_version = db.scalar(select(TicketDraftVersion).where(
        TicketDraftVersion.batch_id == batch_id, TicketDraftVersion.draft_id == draft.id,
        TicketDraftVersion.version == draft.current_version,
    )) if draft else None
    return {"conversation_id": conv.id, "memory": memory.view(db, conv, actor.batch.clock_now, latest_run), "contact": ({"id": contact.id, "display_name": contact.display_name} if contact else None), "customer": ({"customer_id": customer.id, "name": customer.name, "tier": customer.tier} if customer else None),
        "orders": [{"order_id": o.id, "product_id": o.product_id, "product_name": p.name, "color_code": o.color_code, "quantity_m": o.quantity_m, "stage": o.stage, "estimated_date": o.estimated_date} for o, p in orders],
        "latest_run": visible_run(actor, latest_run) if latest_run else None,
        "reply_draft": ({"body": latest_run.reply_draft, "run_id": latest_run.id, "draft_version": latest_run.reply_draft_version, "evidence_refs": latest_run.evidence_refs} if latest_run and latest_run.state == "waiting_review" and latest_run.reply_draft else None),
        "ticket_draft": ({"draft_id": draft.id, "status": draft.status,
            "draft_version": draft_version.version, "title": draft_version.title,
            "description": draft_version.description, "priority": draft_version.priority,
            "order_id": draft_version.order_id, "evidence_refs": draft_version.evidence_refs,
            "conversation_version": draft_version.conversation_version}
            if draft and draft_version and draft_version.conversation_version == conv.current_message_version else None)}


@router.get("/batches/{batch_id}/inventory/available", summary="查询唯一匹配产品的可用库存")
def available_inventory(batch_id: UUID, product_id: str | None = None, color_code: str | None = None, message_id: str = Query(min_length=1), actor: Actor = Depends(require("inventory:read")), db: Session = Depends(get_db)) -> dict:
    batch = actor.batch
    if not product_id and not color_code:
        raise HTTPException(400, detail={"code": "INVENTORY_QUERY_INCOMPLETE", "message": "请提供产品或色号"})
    linked_message = db.get(Message, (batch_id, message_id))
    if linked_message is None or linked_message.direction != "inbound":
        raise HTTPException(404, detail={"code": "SOURCE_MESSAGE_NOT_FOUND", "message": "关联的客户消息不存在"})
    conversation_for(db, actor, linked_message.conversation_id)
    stock_terms = ("库存", "现货", "可用量", "还有多少", "有多少", "inventory", "in stock", "available stock")
    if not any(term in linked_message.content.casefold() for term in stock_terms):
        raise HTTPException(409, detail={"code": "INVENTORY_INTENT_REQUIRED", "message": "当前客户消息未识别为库存咨询"})
    stmt = select(InventorySnapshot).where(InventorySnapshot.batch_id == batch_id)
    if product_id:
        stmt = stmt.where(InventorySnapshot.product_id == product_id)
    if color_code:
        stmt = stmt.where(InventorySnapshot.color_code == color_code)
    rows = db.scalars(stmt.order_by(InventorySnapshot.updated_at.desc())).all()
    latest_by_pair = {}
    for row in rows:
        latest_by_pair.setdefault((row.product_id, row.color_code), row)
    matches = list(latest_by_pair.values())
    if not matches:
        raise HTTPException(404, detail={"code": "INVENTORY_NOT_FOUND", "message": "没有匹配的库存记录"})
    if len(matches) != 1:
        raise HTTPException(409, detail={"code": "INVENTORY_AMBIGUOUS", "message": "匹配到多个产品或色号，请补充查询条件"})
    row = matches[0]
    max_age = batch.policy["stock_max_age_minutes"]
    now = batch.clock_now
    if row.updated_at < now - timedelta(minutes=max_age):
        raise HTTPException(409, detail={"code": "INVENTORY_STALE", "message": "库存数据已超过有效时间"})
    return {"available_quantity": row.available_quantity, "updated_at": row.updated_at}


@router.get("/batches/{batch_id}/knowledge/documents", summary="查询知识文档列表",
            response_model=KnowledgeDocumentListResponse)
def knowledge_documents(batch_id: UUID, page: int = 1, page_size: int = 20, actor: Actor = Depends(require("knowledge:read")), db: Session = Depends(get_db)) -> dict:
    offset, limit = page_bounds(page, page_size)
    chunk_counts = select(
        KnowledgeChunk.batch_id.label("batch_id"),
        KnowledgeChunk.version_id.label("version_id"),
        func.count(KnowledgeChunk.id).label("chunk_count"),
    ).group_by(KnowledgeChunk.batch_id, KnowledgeChunk.version_id).subquery()
    stmt = select(KnowledgeVersion, KnowledgeDocument, KnowledgeChunk.color_code,
                  KnowledgeChunk.id, chunk_counts.c.chunk_count).join(
        KnowledgeDocument,
        (KnowledgeDocument.batch_id == KnowledgeVersion.batch_id)
        & (KnowledgeDocument.id == KnowledgeVersion.document_id),
    ).outerjoin(
        KnowledgeChunk,
        (KnowledgeChunk.batch_id == KnowledgeVersion.batch_id)
        & (KnowledgeChunk.version_id == KnowledgeVersion.id) & (KnowledgeChunk.ordinal == 0),
    ).outerjoin(
        chunk_counts,
        (chunk_counts.c.batch_id == KnowledgeVersion.batch_id)
        & (chunk_counts.c.version_id == KnowledgeVersion.id),
    ).where(KnowledgeVersion.batch_id == batch_id, KnowledgeDocument.trash.is_(None), knowledge_filter(actor))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(
        KnowledgeDocument.title, KnowledgeDocument.id, KnowledgeVersion.version.desc(),
    ).offset(offset).limit(limit)).all()
    users = {user.id: user.display_name for user in db.scalars(select(User).where(
        User.batch_id == batch_id, User.id.in_([doc.created_by for _, doc, *_ in rows if doc.created_by]),
    ))}
    return {"items": [{"document_id": doc.id, "product_id": version.product_id,
                       "color_code": color or version.color_code, "body": version.body, "title": version.title_snapshot or doc.title,
                       "row_version": doc.row_version, "category": version.category, "trust_level": version.trust_level,
                       "version": version.version, "status": version.status,
                       "visibility": version.visibility, "valid_from": version.valid_from,
                       "valid_to": version.valid_to, "imported": chunk_id is not None,
                       "chunk_count": chunk_count or 1, "index_state": version.index_state,
                       "tags": doc.tags or [], "allowed_roles": version.allowed_roles if actor.user.role == "manager" else [], "creator_name": users.get(doc.created_by, "系统"),
                       "created_at": doc.created_at, "updated_at": doc.updated_at,
                       "source_type": version.source_type}
                      for version, doc, color, chunk_id, chunk_count in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/batches/{batch_id}/knowledge/archive", summary="管理层查看全部知识文档目录")
def knowledge_archive(batch_id: UUID, actor: Actor = Depends(require("knowledge:publish")),
                      db: Session = Depends(get_db)) -> dict:
    docs = db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.batch_id == batch_id, KnowledgeDocument.trash.is_(None))
                      .order_by(KnowledgeDocument.title, KnowledgeDocument.id))
    return {"items": [{"id": d.id, "title": d.title} for d in docs]}


@router.get("/batches/{batch_id}/knowledge/documents/{document_id}/versions", summary="查询知识文档版本")
def knowledge_versions(batch_id: UUID, document_id: str, actor: Actor = Depends(require("knowledge:read")), db: Session = Depends(get_db)) -> dict:
    stmt = select(KnowledgeVersion).where(
        KnowledgeVersion.batch_id == batch_id, KnowledgeVersion.document_id == document_id,
    )
    if actor.user.role != "manager":
        stmt = stmt.where(knowledge_filter(actor))
    rows = db.scalars(stmt.order_by(KnowledgeVersion.version.desc())).all()
    doc = db.get(KnowledgeDocument, (batch_id, document_id))
    if doc and doc.trash:
        return {"items": []}
    return {"items": [{**(metadata(doc, r) if actor.user.role == "manager" else {}), "version": r.version, "status": r.status, "visibility": r.visibility, "valid_from": r.valid_from, "valid_to": r.valid_to, "body": r.body} for r in rows]}


@router.get("/batches/{batch_id}/knowledge/documents/{document_id}", summary="读取文档正文与分段")
def knowledge_document_detail(batch_id: UUID, document_id: str,
                              revision: int | None = Query(None, alias="version", ge=1, le=2147483647),
                              actor: Actor = Depends(require("knowledge:read")),
                              db: Session = Depends(get_db)) -> dict:
    doc = db.get(KnowledgeDocument, (batch_id, document_id))
    if not doc or doc.trash:
        raise HTTPException(404, {"code": "NOT_FOUND", "message": "找不到文档"})
    stmt = select(KnowledgeVersion).where(
        KnowledgeVersion.batch_id == batch_id,
        KnowledgeVersion.document_id == document_id,
    )
    current = stmt.where(knowledge_filter(actor))
    if actor.user.role != "manager":
        stmt = current
    if revision is not None:
        stmt = stmt.where(KnowledgeVersion.version == revision)
    version = db.scalar(stmt.order_by(KnowledgeVersion.version.desc()).limit(1))
    if not version:
        raise HTTPException(404, {"code": "NOT_FOUND", "message": "没有可查看的文档内容"})
    chunks = db.scalars(select(KnowledgeChunk).where(
        KnowledgeChunk.batch_id == batch_id,
        KnowledgeChunk.version_id == version.id,
    ).order_by(KnowledgeChunk.ordinal)).all()
    return {
        "document_id": document_id,
        "version": version.version,
        "current_version": db.scalar(current.with_only_columns(func.max(KnowledgeVersion.version))),
        "visibility": version.visibility,
        "product_id": version.product_id,
        "color_code": version.color_code,
        "title": version.title_snapshot or doc.title,
        "status": version.status,
        "index_state": version.index_state,
        "source_type": version.source_type,
        "source_import_id": version.source_import_id,
        "body": version.body,
        "chunks": [{
            "id": chunk.id,
            "ordinal": chunk.ordinal,
            "section_path": chunk.section_path,
            "start_char": chunk.start_char,
            "end_char": chunk.end_char,
            "text": chunk.text,
            "source_spans": chunk.source_spans,
        } for chunk in chunks] or [{
            "id": version.id, "ordinal": 0, "section_path": "正文", "start_char": 0,
            "end_char": len(version.body), "text": version.body, "source_spans": [],
        }],
    }


@router.get("/batches/{batch_id}/knowledge/search-options", summary="命中测试可用模式与当前批次参数")
def search_options(batch_id: UUID, actor: Actor = Depends(require("conversation:read")), db: Session = Depends(get_db)):
    settings = model_settings(resolve_models(db, batch_id, get_settings()), actor.batch.policy)
    vector = settings.embedding_mode == "local" and (bool(settings.embedding_endpoint) or local_encoder(settings.embedding_model_path) is not None)
    return {
        "vector": vector, "model": settings.embedding_model if vector else None,
        "mode": default_retrieval(settings) if vector else "keyword",
        "rerank_available": vector and configured(resolve_models(db, batch_id, get_settings())),
        "rerank": vector and configured(settings),
        "reranker_top_n": settings.reranker_top_n, "reranker_timeout_ms": settings.reranker_timeout_ms,
        "top_k": settings.knowledge_top_k, "min_cosine": settings.knowledge_min_cosine,
        "min_lexical": actor.batch.policy.get("knowledge_min_lexical_score", settings.knowledge_min_lexical_score),
    }


@router.post(
    "/batches/{batch_id}/knowledge/search", summary="按权限检索知识并返回排序结果",
    response_model=KnowledgeSearchResponse,
)
def knowledge_search(
    batch_id: UUID, body: KnowledgeSearchRequest, actor: Actor = Depends(require("knowledge:read")),
    db: Session = Depends(get_db),
) -> dict:
    if body.scope == "internal":
        actor.require("knowledge:internal")
    actor.require("conversation:read")
    product_id, color = body.product_id, body.color_code
    if body.message_id:
        message = db.get(Message, (batch_id, body.message_id))
        if message is None or message.direction != "inbound":
            raise HTTPException(404, detail={"code": "SOURCE_MESSAGE_NOT_FOUND", "message": "关联的客户消息不存在"})
        conversation_for(db, actor, message.conversation_id)
        entities = source_entities(db, message)
        product_id = product_id or entities.get("product_id")
        color = color or entities.get("color_code")
        if entities.get("color_code") and body.color_code and entities["color_code"] != body.color_code:
            raise HTTPException(409, {"code": "COLOR_MISMATCH", "message": "色号与关联消息不一致"})
        if entities.get("product_id") and body.product_id and body.product_id != entities["product_id"]:
            raise HTTPException(409, detail={"code": "PRODUCT_MISMATCH", "message": "查询型号与这条消息已确认的型号不一致"})
    query = body.query.strip()
    if not query:
        raise HTTPException(422, detail={"code": "VALIDATION_ERROR", "message": "查询内容不能为空"})
    if not body.message_id and not product_id:
        models = set(re.findall(r"(?<![A-Z0-9-])JX-?(\d{3})(?![A-Z0-9-])", query.upper()))
        if len(models) == 1:
            product_id = "JX-" + models.pop()
    stored = model_settings(resolve_models(db, batch_id, get_settings()), actor.batch.policy)
    model = body.mode
    if model == "auto":
        model = default_retrieval(stored)
    if model in ("vector", "hybrid") and stored.embedding_mode != "local":
        raise HTTPException(409, {"code": "VECTOR_UNAVAILABLE", "message": "本地向量模型尚未启用"})
    if body.rerank and (model != "hybrid" or not configured(resolve_models(db, batch_id, get_settings()))):
        raise HTTPException(409, {"code": "RERANK_UNAVAILABLE", "message": "本地重排模型尚未启用"})
    effective = stored.model_copy(update={
        "reranker_mode": stored.reranker_mode if body.rerank is None else "local" if body.rerank else "off",
    })
    started = time.perf_counter()
    result = search(
        db, actor.batch, query, product_id, effective,
        scope=body.scope, top_k=body.top_k if "top_k" in body.model_fields_set else actor.batch.policy.get("knowledge_top_k", body.top_k), color_code=color,
        mode=model,
        min_cosine=body.min_cosine,
        min_lexical=body.min_lexical,
        unrestricted_filters=body.message_id is None,
    )

    if result.error and result.rerank_status != "fallback" and body.mode in ("vector", "hybrid"):
        raise HTTPException(409, {"code": result.error, "message": "向量检索不可用，请检查本地模型并为缺失向量的文档重建索引。"})
    public = body.scope == "public"
    fields = requested(query) if any(term in query for words in TERMS.values() for term in words) else []
    return {
        **result.summary(), "trace_id": None,
        "product_id": product_id, "color_code": color, "error_code": result.error,
        "rerank_ms": result.elapsed_ms, "candidate_count": len(result.candidates),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "items": [
            {**hit.metadata(rank), "snippet": hit.text if hit.chunk else hit.text[:240],
             "cosine_score": hit.cosine, "lexical_score": hit.lexical,
             "product_id": hit.version.product_id,
             "color_code": hit.chunk.color_code if hit.chunk and hit.chunk.color_code else hit.version.color_code,
             "purpose": "customer" if public else "staff", "supported_fields": list(supported(hit)),
             "usable": public and not result.error and set(fields).issubset(supported(hit))}
            for rank, hit in enumerate(result.hits, 1)
        ],
    }


@router.get("/batches/{batch_id}/tickets", summary="查询预置历史工单")
def tickets(batch_id: UUID, page: int = 1, page_size: int = 20, actor: Actor = Depends(require("ticket:read")), db: Session = Depends(get_db)) -> dict:
    offset, limit = page_bounds(page, page_size)
    stmt = select(Ticket).where(Ticket.batch_id == batch_id, ticket_filter(actor))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(Ticket.created_at.desc(), Ticket.id).offset(offset).limit(limit)).all()
    intents = dict(db.execute(select(AiRun.message_id, AiRun.intent).where(
        AiRun.batch_id == batch_id, AiRun.message_id.in_([t.message_id for t in rows])
    )).all())
    return {"items": [{"ticket_id": r.id, "intent": intents.get(r.message_id), "title": r.title or r.customer_text, "description": r.description, "customer_text": r.customer_text, "order_id": r.order_id, "status": r.status, "priority": r.priority, "assignee_id": r.assigned_to, "row_version": r.row_version, "sla_due_at": r.sla_due_at, "conversation_id": r.conversation_id, "customer_id": r.customer_id, "source_type": r.source_type, "created_at": r.created_at} for r in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/batches/{batch_id}/tickets/{ticket_id}", summary="查询工单详情和事件")
def ticket_detail(batch_id: UUID, ticket_id: str, actor: Actor = Depends(require("ticket:read")), db: Session = Depends(get_db)) -> dict:
    ticket = db.scalar(select(Ticket).where(
        Ticket.batch_id == batch_id, Ticket.id == ticket_id, ticket_filter(actor),
    ))
    if not ticket:
        raise HTTPException(404, detail={"code": "TICKET_NOT_FOUND", "message": "工单不可用"})
    events = db.scalars(select(TicketEvent).where(
        TicketEvent.batch_id == batch_id, TicketEvent.ticket_id == ticket.id,
    ).order_by(TicketEvent.sequence_no)).all()
    return {
        "ticket_id": ticket.id, "title": ticket.title or ticket.customer_text,
        "description": ticket.description, "customer_text": ticket.customer_text,
        "order_id": ticket.order_id, "status": ticket.status, "priority": ticket.priority,
        "assignee_id": ticket.assigned_to, "row_version": ticket.row_version,
        "sla_due_at": ticket.sla_due_at, "conversation_id": ticket.conversation_id,
        "customer_id": ticket.customer_id, "source_type": ticket.source_type,
        "created_at": ticket.created_at,
        "events": [{"event_id": event.id, "sequence_no": event.sequence_no,
                     "event_type": event.event_type, "from_status": event.from_status,
                     "to_status": event.to_status, "actor_id": event.actor_id,
                     "actor_role": event.actor_role, "note": event.note,
                     "evidence_refs": event.evidence_refs, "details": event.details,
                     "created_at": event.created_at} for event in events],
    }


def replay_inbound(db, actor, body, identity, existing, response):
    batch = actor.batch
    conv = conversation_for(db, actor, existing.conversation_id, lock=True)
    if (existing.direction != "inbound" or conv.contact_identity_id != (identity.id if identity else None)
            or (identity and not memory.valid_identity(db, conv))
            or (body.conversation_id and body.conversation_id != conv.id)):
        raise HTTPException(409, {"code": "SOURCE_CONFLICT", "message": "消息归属不匹配"})
    response.status_code = status.HTTP_200_OK
    run = db.scalar(select(AiRun).where(AiRun.batch_id == batch.id, AiRun.message_id == existing.id))
    if ((not run or run.state == "running") and existing.inbound_seq == conv.current_message_version
            and existing.inbound_seq > conv.context_after_seq and conv.status != "closed"
            and conv.owner_mode in {"ai", "human_copilot"}):
        run = run_message(db, batch, existing, conv)
    return {"batch_id": batch.id, "conversation_id": conv.id, "message_id": existing.id,
            "current_message_version": conv.current_message_version, "owner_mode": conv.owner_mode,
            "archived": bool(existing.ingested_at and not existing.inbound_seq),
            "duplicate": True, "ai_run": visible_run(actor, run) if run else None}


@router.post("/batches/{batch_id}/messages:ingest", status_code=201, summary="幂等接收入站消息")
def ingest_message(batch_id: UUID, body: IngestMessageRequest, response: Response, actor: Actor = Depends(require("message:ingest")), db: Session = Depends(get_db)) -> dict:
    batch = actor.batch
    identity = db.scalar(select(ContactIdentity).where(ContactIdentity.batch_id == batch_id, ContactIdentity.channel == body.channel, ContactIdentity.account == body.channel_account, ContactIdentity.external_id == body.external_contact_id).with_for_update())
    existing = db.scalar(select(Message).where(Message.batch_id == batch_id, Message.channel == body.channel, Message.channel_account == body.channel_account, Message.source_message_id == body.source_message_id))
    if existing:
        return replay_inbound(db, actor, body, identity, existing, response)
    contact_id = identity.contact_id if identity else None
    customer_id = None
    if contact_id:
        contact = db.get(Contact, (batch_id, contact_id))
        customer_id = contact.customer_id if contact else None
    conv = None
    if body.conversation_id:
        conv = conversation_for(db, actor, body.conversation_id, lock=True)
        if (identity and not conv.contact_identity_id and conv.contact_id == contact_id
                and conv.customer_id == customer_id and conv.channel == body.channel
                and conv.channel_account == body.channel_account):
            count = db.scalar(select(func.count()).select_from(ContactIdentity).where(
                ContactIdentity.batch_id == batch_id, ContactIdentity.contact_id == contact_id,
                ContactIdentity.channel == body.channel, ContactIdentity.account == body.channel_account))
            if count == 1:
                memory.clear(conv)
                conv.contact_identity_id = identity.id
        if not contact_id or conv.contact_identity_id != identity.id or conv.customer_id != customer_id or conv.contact_id != contact_id or conv.channel != body.channel or conv.channel_account != body.channel_account:
            raise HTTPException(403, detail={"code": "CONVERSATION_SCOPE_MISMATCH", "message": "会话与渠道身份不匹配"})
        if conv.status == "closed":
            raise HTTPException(409, detail={"code": "CONVERSATION_CLOSED", "message": "已关闭的会话不能继续接收消息"})
    elif contact_id:
        matches = db.scalars(select(Conversation).where(
            Conversation.batch_id == batch_id, Conversation.contact_identity_id == identity.id,
            Conversation.customer_id == customer_id, Conversation.contact_id == contact_id,
            Conversation.channel == body.channel, Conversation.channel_account == body.channel_account,
            Conversation.status != "closed").limit(2).with_for_update()).all()
        if len(matches) > 1:
            raise HTTPException(409, {"code": "AMBIGUOUS_CONVERSATION", "message": "存在多个会话，请指定会话"})
        if matches:
            conv = conversation_for(db, actor, matches[0].id, lock=True)
    if conv is None:
        conv = Conversation(batch_id=batch_id, id=f"CV-{uuid4().hex[:12]}", customer_id=customer_id, contact_id=contact_id, contact_identity_id=identity.id if identity else None, channel=body.channel, channel_account=body.channel_account, status="new", owner_mode="ai", current_message_version=0, last_message_at=body.received_at)
        db.add(conv)
        db.flush()
    if body.channel_seq is not None:
        if conv.last_channel_seq is not None and body.channel_seq <= conv.last_channel_seq:
            msg_id = f"MSG-{uuid4().hex[:12]}"
            db.add(Message(batch_id=batch_id, id=msg_id, conversation_id=conv.id, channel=body.channel,
                           channel_account=body.channel_account, source_message_id=body.source_message_id,
                           direction="inbound", content=body.content, attachment_refs=body.attachments,
                           channel_seq=body.channel_seq, ingested_at=datetime.now(UTC), created_at=body.received_at))
            db.commit()
            return {"batch_id": batch_id, "conversation_id": conv.id, "message_id": msg_id, "archived": True,
                    "current_message_version": conv.current_message_version, "owner_mode": conv.owner_mode,
                    "duplicate": False, "ai_run": None}
        conv.last_channel_seq = body.channel_seq
    stale_runs = db.scalars(select(AiRun).where(
        AiRun.batch_id == batch_id, AiRun.conversation_id == conv.id,
        AiRun.state == "waiting_review", AiRun.reply_draft.is_not(None),
    ).with_for_update()).all()
    for stale_run in stale_runs:
        stale_run.state = "invalidated"
    msg_id = f"MSG-{uuid4().hex[:12]}"
    conv.current_message_version += 1
    conv.last_message_at = body.received_at
    db.add(Message(batch_id=batch_id, id=msg_id, inbound_seq=conv.current_message_version, channel_seq=body.channel_seq, ingested_at=datetime.now(UTC), conversation_id=conv.id, channel=body.channel, channel_account=body.channel_account, source_message_id=body.source_message_id, direction="inbound", status="received", content=body.content, attachment_refs=body.attachments, evidence_refs=[], created_at=body.received_at))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Message).where(Message.batch_id == batch_id, Message.channel == body.channel, Message.channel_account == body.channel_account, Message.source_message_id == body.source_message_id))
        if existing:
            return replay_inbound(db, actor, body, identity, existing, response)
        raise
    stored_message = db.get(Message, (batch_id, msg_id))
    stored_conversation = conversation_for(db, actor, conv.id, lock=True)
    ai_run = None
    db.refresh(stored_conversation)
    if (stored_conversation.owner_mode in {"ai", "human_copilot"} and stored_conversation.status != "closed"
            and stored_message.inbound_seq == stored_conversation.current_message_version
            and stored_message.inbound_seq > stored_conversation.context_after_seq):
        ai_run = run_message(db, batch, stored_message, stored_conversation)
    return {"batch_id": batch_id, "conversation_id": conv.id, "message_id": msg_id, "current_message_version": conv.current_message_version, "owner_mode": stored_conversation.owner_mode, "duplicate": False, "ai_run": visible_run(actor, ai_run) if ai_run else None}


@router.get("/batches/{batch_id}/assignees", summary="当前可分派的协作人员")
def assignees(batch_id: UUID, actor: Actor = Depends(require("ticket:assign")), db: Session = Depends(get_db)):
    rows = db.scalars(select(User).join(
        Membership, (User.batch_id == Membership.batch_id) & (User.id == Membership.user_id)
    ).where(User.batch_id == batch_id, User.active, User.role.in_(["quality", "sales", "planner"]))
      .order_by(User.role, User.id))
    return {"items": [{"id": row.id, "display_name": row.display_name, "role": row.role} for row in rows]}


@router.get("/batches/{batch_id}/knowledge/drafts", summary="管理层待发布知识")
def knowledge_drafts(batch_id: UUID, include_disabled: bool = False, actor: Actor = Depends(require("knowledge:publish")),
                     db: Session = Depends(get_db)):
    condition = KnowledgeVersion.status == "draft"
    if include_disabled:
        latest = select(KnowledgeVersion.document_id, func.max(KnowledgeVersion.version).label("number")).where(
            KnowledgeVersion.batch_id == batch_id).group_by(KnowledgeVersion.document_id).subquery()
        condition |= (KnowledgeVersion.status == "disabled") & select(latest).where(
            latest.c.document_id == KnowledgeVersion.document_id,
            latest.c.number == KnowledgeVersion.version,
        ).exists()
    rows = db.execute(select(KnowledgeVersion, KnowledgeDocument, KnowledgeChunk.import_id).join(
        KnowledgeDocument, (KnowledgeDocument.batch_id == KnowledgeVersion.batch_id)
        & (KnowledgeDocument.id == KnowledgeVersion.document_id)
    ).outerjoin(KnowledgeChunk, (KnowledgeChunk.batch_id == KnowledgeVersion.batch_id)
                & (KnowledgeChunk.version_id == KnowledgeVersion.id) & (KnowledgeChunk.ordinal == 0))
    .where(KnowledgeVersion.batch_id == batch_id, KnowledgeDocument.trash.is_(None), condition))
    creators = dict(db.execute(select(User.id, User.display_name).where(User.batch_id == batch_id)).all())
    return {"items": [{"id": doc.id, "status": version.status, "tags": doc.tags,
                       "created_at": doc.created_at, "updated_at": doc.updated_at,
                       "creator_name": creators.get(doc.created_by, "系统"), **metadata(doc, version), "body": version.body, "version": version.version,
                       "visibility": version.visibility, "product_id": version.product_id,
                       "category": version.category, "source_type": version.source_type,
                       "source_ticket_id": version.source_ticket_id,
                       "chunk_count": db.scalar(select(func.count()).select_from(KnowledgeChunk).where(
                           KnowledgeChunk.batch_id == version.batch_id,
                           KnowledgeChunk.version_id == version.id,
                       )) or 1,
                       "imported": imported is not None} for version, doc, imported in rows]}
