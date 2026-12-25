from datetime import timedelta
import re
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    AiRun, ContactIdentity, Conversation, Customer, CustomerOrder, DemoBatch,
    InventorySnapshot, KnowledgeDocument, KnowledgeVersion,
    Message, Product, Ticket,
)
from app.db.session import get_db
from app.schemas import CreateBatchRequest, IngestMessageRequest, KnowledgeSearchRequest
from app.services.demo_batches import batch_response, create_batch
from app.services.agent_workflow import run_message, run_response
from app.services.embeddings import encode_texts

router = APIRouter(tags=["Demo data"])


def require_batch(db: Session, batch_id: UUID) -> DemoBatch:
    batch = db.get(DemoBatch, batch_id)
    if batch is None:
        raise HTTPException(404, detail={"code": "BATCH_NOT_FOUND", "message": "演示批次不存在"})
    return batch


def page_bounds(page: int, page_size: int) -> tuple[int, int]:
    if page < 1 or page_size < 1 or page_size > 100:
        raise HTTPException(422, detail={"code": "INVALID_PAGINATION", "message": "分页参数无效"})
    return (page - 1) * page_size, page_size


@router.post("/demo-batches", status_code=201, summary="创建隔离的模拟数据批次")
def post_batch(
    body: CreateBatchRequest,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=200),
    db: Session = Depends(get_db),
) -> dict:
    batch, duplicate = create_batch(db, body, idempotency_key)
    return {**batch_response(batch), "duplicate": duplicate}


@router.get("/demo-batches/current", summary="获取最近的活动演示批次")
def current_batch(db: Session = Depends(get_db)) -> dict:
    batch = db.scalar(select(DemoBatch).where(DemoBatch.status == "active").order_by(DemoBatch.created_at.desc()).limit(1))
    if batch is None:
        raise HTTPException(404, detail={"code": "ACTIVE_BATCH_NOT_FOUND", "message": "当前没有活动批次"})
    return batch_response(batch)


@router.get("/batches/{batch_id}/conversations", summary="分页查询会话")
def conversations(
    batch_id: UUID, status_filter: str | None = Query(default=None, alias="status"),
    owner_mode: str | None = None, page: int = 1, page_size: int = 20,
    db: Session = Depends(get_db),
) -> dict:
    require_batch(db, batch_id)
    offset, limit = page_bounds(page, page_size)
    stmt = select(Conversation).where(Conversation.batch_id == batch_id)
    if status_filter:
        stmt = stmt.where(Conversation.status == status_filter)
    if owner_mode:
        stmt = stmt.where(Conversation.owner_mode == owner_mode)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(Conversation.last_message_at.desc()).offset(offset).limit(limit)).all()
    return {"items": [{"conversation_id": r.id, "customer_id": r.customer_id, "status": r.status,
        "owner_mode": r.owner_mode, "assignee_id": r.assignee_id, "current_message_version": r.current_message_version,
        "channel": r.channel, "channel_account": r.channel_account, "last_message_at": r.last_message_at} for r in rows],
        "page": page, "page_size": page_size, "total": total}


@router.get("/batches/{batch_id}/conversations/{conversation_id}", summary="查询会话详情")
def conversation_detail(batch_id: UUID, conversation_id: str, db: Session = Depends(get_db)) -> dict:
    require_batch(db, batch_id)
    row = db.get(Conversation, (batch_id, conversation_id))
    if row is None:
        raise HTTPException(404, detail={"code": "CONVERSATION_NOT_FOUND", "message": "会话不存在"})
    latest_run = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.conversation_id == conversation_id).order_by(AiRun.created_at.desc()).limit(1))
    return {
        "conversation_id": row.id,
        "customer_id": row.customer_id,
        "status": row.status,
        "owner_mode": row.owner_mode,
        "assignee_id": row.assignee_id,
        "current_message_version": row.current_message_version,
        "latest_run_id": latest_run.id if latest_run else None,
        "channel": row.channel,
        "channel_account": row.channel_account,
        "last_message_at": row.last_message_at,
        "latest_run": run_response(latest_run) if latest_run else None,
    }


@router.get("/batches/{batch_id}/conversations/{conversation_id}/messages", summary="查询消息时间线")
def conversation_messages(batch_id: UUID, conversation_id: str, page: int = 1, page_size: int = 100, db: Session = Depends(get_db)) -> dict:
    require_batch(db, batch_id)
    offset, limit = page_bounds(page, page_size)
    stmt = select(Message).where(Message.batch_id == batch_id, Message.conversation_id == conversation_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(Message.created_at.asc()).offset(offset).limit(limit)).all()
    return {"items": [{"message_id": r.id, "direction": r.direction, "status": r.status, "content": r.content, "created_at": r.created_at,
        "automated": r.direction == "outbound" and r.id.endswith("-AI")} for r in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/batches/{batch_id}/conversations/{conversation_id}/context", summary="查询会话业务上下文")
def conversation_context(batch_id: UUID, conversation_id: str, db: Session = Depends(get_db)) -> dict:
    require_batch(db, batch_id)
    conv = db.get(Conversation, (batch_id, conversation_id))
    if conv is None:
        raise HTTPException(404, detail={"code": "CONVERSATION_NOT_FOUND", "message": "会话不存在"})
    customer = db.get(Customer, (batch_id, conv.customer_id)) if conv.customer_id else None
    orders = db.execute(select(CustomerOrder, Product).join(Product, (Product.batch_id == CustomerOrder.batch_id) & (Product.id == CustomerOrder.product_id)).where(CustomerOrder.batch_id == batch_id, CustomerOrder.customer_id == conv.customer_id)).all()
    latest_run = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.conversation_id == conversation_id).order_by(AiRun.created_at.desc()).limit(1))
    return {"conversation_id": conv.id, "customer": ({"customer_id": customer.id, "name": customer.name, "tier": customer.tier} if customer else None),
        "orders": [{"order_id": o.id, "product_id": o.product_id, "product_name": p.name, "color_code": o.color_code, "quantity_m": o.quantity_m, "stage": o.stage, "estimated_date": o.estimated_date} for o, p in orders],
        "latest_run": run_response(latest_run) if latest_run else None,
        "reply_draft": ({"body": latest_run.reply_draft, "run_id": latest_run.id, "evidence_refs": latest_run.evidence_refs} if latest_run and latest_run.reply_draft else None),
        "ticket_draft": None}


@router.get("/batches/{batch_id}/inventory/available", summary="查询唯一匹配产品的可用库存")
def available_inventory(batch_id: UUID, product_id: str | None = None, color_code: str | None = None, message_id: str = Query(min_length=1), db: Session = Depends(get_db)) -> dict:
    batch = require_batch(db, batch_id)
    if not product_id and not color_code:
        raise HTTPException(400, detail={"code": "INVENTORY_QUERY_INCOMPLETE", "message": "请提供产品或色号"})
    linked_message = db.get(Message, (batch_id, message_id))
    if linked_message is None or linked_message.direction != "inbound":
        raise HTTPException(404, detail={"code": "SOURCE_MESSAGE_NOT_FOUND", "message": "关联的客户消息不存在"})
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
    max_age = int(batch.configuration.get("policy", {}).get("stock_max_age_minutes", 30))
    now = batch.initial_time
    if row.updated_at < now - timedelta(minutes=max_age):
        raise HTTPException(409, detail={"code": "INVENTORY_STALE", "message": "库存数据已超过有效时间"})
    return {"available_quantity": row.available_quantity, "updated_at": row.updated_at}


@router.get("/batches/{batch_id}/knowledge/documents", summary="查询知识文档列表")
def knowledge_documents(batch_id: UUID, page: int = 1, page_size: int = 20, db: Session = Depends(get_db)) -> dict:
    require_batch(db, batch_id)
    offset, limit = page_bounds(page, page_size)
    stmt = select(KnowledgeVersion, KnowledgeDocument).join(KnowledgeDocument, (KnowledgeDocument.batch_id == KnowledgeVersion.batch_id) & (KnowledgeDocument.id == KnowledgeVersion.document_id)).where(KnowledgeVersion.batch_id == batch_id, KnowledgeVersion.status == "published")
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(KnowledgeDocument.title, KnowledgeVersion.version.desc()).offset(offset).limit(limit)).all()
    return {"items": [{"document_id": d.id, "title": d.title, "version": v.version, "status": v.status, "visibility": v.visibility, "valid_from": v.valid_from, "valid_to": v.valid_to} for v, d in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/batches/{batch_id}/knowledge/documents/{document_id}/versions", summary="查询知识文档版本")
def knowledge_versions(batch_id: UUID, document_id: str, db: Session = Depends(get_db)) -> dict:
    require_batch(db, batch_id)
    rows = db.scalars(select(KnowledgeVersion).where(KnowledgeVersion.batch_id == batch_id, KnowledgeVersion.document_id == document_id).order_by(KnowledgeVersion.version.desc())).all()
    return {"items": [{"version": r.version, "status": r.status, "visibility": r.visibility, "valid_from": r.valid_from, "valid_to": r.valid_to, "body": r.body} for r in rows]}


@router.post("/batches/{batch_id}/knowledge/search", summary="执行可解释的词项知识检索")
def knowledge_search(batch_id: UUID, body: KnowledgeSearchRequest, db: Session = Depends(get_db)) -> dict:
    require_batch(db, batch_id)
    query = body.query.strip()
    now = require_batch(db, batch_id).initial_time
    stmt = select(KnowledgeVersion).where(KnowledgeVersion.batch_id == batch_id, KnowledgeVersion.status == "published", KnowledgeVersion.visibility == body.scope, KnowledgeVersion.valid_from <= now, (KnowledgeVersion.valid_to.is_(None) | (KnowledgeVersion.valid_to >= now)))
    product_id = body.product_id
    if product_id:
        stmt = stmt.where((KnowledgeVersion.product_id.is_(None)) | (KnowledgeVersion.product_id == product_id))
    terms: list[str] = []
    for token in re.findall(r"[a-z0-9][a-z0-9-]*|[\u4e00-\u9fff]+", query.lower()):
        if re.fullmatch(r"[\u4e00-\u9fff]+", token):
            terms.extend(token[index : index + 2] for index in range(max(1, len(token) - 1)))
        else:
            terms.append(token)
    hits = []
    base = stmt.with_only_columns(KnowledgeVersion, KnowledgeDocument).join(
        KnowledgeDocument,
        (KnowledgeDocument.batch_id == KnowledgeVersion.batch_id)
        & (KnowledgeDocument.id == KnowledgeVersion.document_id),
    )
    query_vector = encode_texts([query])
    search_mode = "mock_keyword"
    if query_vector:
        distance = KnowledgeVersion.embedding.cosine_distance(query_vector[0])
        rows = db.execute(base.where(KnowledgeVersion.embedding.is_not(None)).add_columns(distance.label("distance")).order_by(distance).limit(body.top_k)).all()
        hits = [(max(0.0, 1.0 - float(distance_value)), row) for row, _document, distance_value in rows]
        search_mode = "local_bge"
    else:
        matches = db.execute(base).all()
        for row, document in matches:
            haystack = f"{row.body} {document.title}".lower()
            score = sum(1 for term in terms if term in haystack) / max(1, len(terms))
            if score:
                hits.append((score, row))
        hits.sort(key=lambda item: item[0], reverse=True)
    return {"items": [{"document_id": row.document_id, "version": row.version, "snippet": row.body[:240], "score": float(score), "usable": True} for score, row in hits[: body.top_k]], "trace_id": None, "search_mode": search_mode}


@router.get("/batches/{batch_id}/tickets", summary="查询预置历史工单")
def tickets(batch_id: UUID, page: int = 1, page_size: int = 20, db: Session = Depends(get_db)) -> dict:
    require_batch(db, batch_id)
    offset, limit = page_bounds(page, page_size)
    stmt = select(Ticket).where(Ticket.batch_id == batch_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(Ticket.created_at.desc()).offset(offset).limit(limit)).all()
    return {"items": [{"ticket_id": r.id, "status": r.status, "priority": r.priority, "assignee_id": r.assigned_to, "sla_due_at": r.sla_due_at, "conversation_id": r.conversation_id, "customer_id": r.customer_id, "source_type": r.source_type, "created_at": r.created_at} for r in rows], "page": page, "page_size": page_size, "total": total}


@router.post("/batches/{batch_id}/messages:ingest", status_code=201, summary="幂等接收入站消息")
def ingest_message(batch_id: UUID, body: IngestMessageRequest, response: Response, db: Session = Depends(get_db)) -> dict:
    batch = require_batch(db, batch_id)
    existing = db.scalar(select(Message).where(Message.batch_id == batch_id, Message.channel == body.channel, Message.channel_account == body.channel_account, Message.source_message_id == body.source_message_id))
    if existing:
        response.status_code = status.HTTP_200_OK
        prior_run = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.message_id == existing.id))
        if prior_run is None and existing.direction == "inbound":
            existing_batch = batch
            existing_conversation = db.get(Conversation, (batch_id, existing.conversation_id))
            if existing_conversation is not None:
                prior_run = run_message(db, existing_batch, existing, existing_conversation)
        conversation = db.get(Conversation, (batch_id, existing.conversation_id))
        return {"batch_id": batch_id, "conversation_id": existing.conversation_id, "message_id": existing.id, "current_message_version": conversation.current_message_version if conversation else None, "duplicate": True, "ai_run": run_response(prior_run) if prior_run else None}
    identity = db.scalar(select(ContactIdentity).where(ContactIdentity.batch_id == batch_id, ContactIdentity.channel == body.channel, ContactIdentity.account == body.channel_account, ContactIdentity.external_id == body.external_contact_id))
    contact_id = identity.contact_id if identity else None
    customer_id = None
    if contact_id:
        from app.db.models import Contact
        contact = db.get(Contact, (batch_id, contact_id))
        customer_id = contact.customer_id if contact else None
    conv = None
    if body.conversation_id:
        conv = db.get(Conversation, (batch_id, body.conversation_id))
        if conv is None:
            raise HTTPException(404, detail={"code": "CONVERSATION_NOT_FOUND", "message": "会话不存在"})
        if not contact_id or conv.contact_id != contact_id or conv.channel != body.channel or conv.channel_account != body.channel_account:
            raise HTTPException(403, detail={"code": "CONVERSATION_SCOPE_MISMATCH", "message": "会话与渠道身份不匹配"})
        if conv.status == "closed":
            raise HTTPException(409, detail={"code": "CONVERSATION_CLOSED", "message": "已关闭的会话不能继续接收消息"})
    elif contact_id:
        conv = db.scalar(select(Conversation).where(Conversation.batch_id == batch_id, Conversation.contact_id == contact_id, Conversation.status != "closed").order_by(Conversation.last_message_at.desc()).limit(1))
    if conv is None:
        conv = Conversation(batch_id=batch_id, id=f"CV-{uuid4().hex[:12]}", customer_id=customer_id, contact_id=contact_id, channel=body.channel, channel_account=body.channel_account, status="new", owner_mode="ai", current_message_version=0, last_message_at=body.received_at)
        db.add(conv)
        db.flush()
    msg_id = f"MSG-{uuid4().hex[:12]}"
    conv.current_message_version += 1
    conv.last_message_at = body.received_at
    db.add(Message(batch_id=batch_id, id=msg_id, conversation_id=conv.id, channel=body.channel, channel_account=body.channel_account, source_message_id=body.source_message_id, direction="inbound", status="received", content=body.content, attachment_refs=body.attachments, created_at=body.received_at))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Message).where(Message.batch_id == batch_id, Message.channel == body.channel, Message.channel_account == body.channel_account, Message.source_message_id == body.source_message_id))
        if existing:
            response.status_code = status.HTTP_200_OK
            prior_run = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.message_id == existing.id))
            if prior_run is None and existing.direction == "inbound":
                existing_conversation = db.get(Conversation, (batch_id, existing.conversation_id))
                if existing_conversation is not None:
                    prior_run = run_message(db, batch, existing, existing_conversation)
            conversation = db.get(Conversation, (batch_id, existing.conversation_id))
            return {"batch_id": batch_id, "conversation_id": existing.conversation_id, "message_id": existing.id, "current_message_version": conversation.current_message_version if conversation else None, "duplicate": True, "ai_run": run_response(prior_run) if prior_run else None}
        raise
    stored_message = db.get(Message, (batch_id, msg_id))
    stored_conversation = db.get(Conversation, (batch_id, conv.id))
    ai_run = run_message(db, batch, stored_message, stored_conversation)
    return {"batch_id": batch_id, "conversation_id": conv.id, "message_id": msg_id, "current_message_version": conv.current_message_version, "duplicate": False, "ai_run": run_response(ai_run)}
