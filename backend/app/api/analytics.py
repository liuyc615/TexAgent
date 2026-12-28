from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BeforeValidator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timezone import SHANGHAI, TIME_ZONE, shanghai_time
from app.db.models import AiRun, AuditLog, Conversation, Customer, CustomerFeedback, CustomerOrder, KnowledgeCitation, Message, MessageKnowledgeRef, Ticket, TicketEvent, TraceEvent
from app.db.session import get_db
from app.dependencies.auth import Actor, require
from app.services import issue_analysis
from app.services.authorization import conversation_filter, ticket_filter

router = APIRouter(tags=["Analytics"])


@router.get("/batches/{batch_id}/analytics/issues", summary="问题分布、库存查询结果与自动回复趋势")
def issues(batch_id: UUID, actor: Actor = Depends(require("analytics:read")), db: Session = Depends(get_db)) -> dict:
    return issue_analysis.issues(db, actor)


@router.get("/batches/{batch_id}/analytics/issues/{intent}", summary="按问题类型复查原始建议和最终回执")
def examples(batch_id: UUID, intent: str, page: int = Query(1, ge=1),
             actor: Actor = Depends(require("analytics:read")), db: Session = Depends(get_db)) -> dict:
    actor.require("trace:read")
    return issue_analysis.examples(db, actor, intent, page)


@router.get("/batches/{batch_id}/analytics/drilldown", summary="按授权范围筛选会话或工单明细")
def analytics_drilldown(
    batch_id: UUID,
    kind: str = "conversations",
    from_date: date | None = Query(default=None, alias="from"),
    to_date: date | None = Query(default=None, alias="to"),
    channel: str | None = None,
    customer_tier: str | None = None,
    status: str | None = None,
    intent: str | None = None,
    assignee: str | None = None,
    sla: str | None = None,
    hour: int | None = Query(default=None, ge=0, le=23),
    response_bucket: Literal["under_1m", "1_5m", "5_15m", "over_15m", "unresponded"] | None = None,
    date_basis: Literal["created", "closed"] = "created",
    page: int = 1,
    page_size: int = 20,
    actor: Actor = Depends(require("analytics:read")),
    db: Session = Depends(get_db),
) -> dict:
    from fastapi import HTTPException

    if kind not in {"conversations", "tickets"}:
        raise HTTPException(422, {"code": "INVALID_DRILLDOWN_KIND", "message": "仅支持会话或工单明细"})
    if page < 1 or page_size < 1 or page_size > 100:
        raise HTTPException(422, {"code": "INVALID_PAGINATION", "message": "分页参数无效"})
    if from_date and to_date and to_date < from_date:
        raise HTTPException(422, {"code": "INVALID_DATE_RANGE", "message": "结束日期不能早于开始日期"})
    if from_date and to_date and (to_date - from_date).days > 90:
        raise HTTPException(422, {"code": "INVALID_DATE_RANGE", "message": "明细日期范围最多 91 天"})
    if customer_tier and customer_tier not in {"key", "standard", "new"}:
        raise HTTPException(422, {"code": "INVALID_CUSTOMER_TIER", "message": "客户等级无效"})
    start_at = datetime.combine(from_date, time.min, tzinfo=SHANGHAI) if from_date else None
    end_at = datetime.combine(to_date + timedelta(days=1), time.min, tzinfo=SHANGHAI) if to_date else None
    offset = (page - 1) * page_size

    if sla and (kind != "tickets" or sla not in {"due", "overdue", "soon"}):
        raise HTTPException(422, {"code": "INVALID_SLA", "message": "工单时限筛选无效"})
    if kind == "tickets" and (hour is not None or response_bucket):
        raise HTTPException(422, {"code": "INVALID_FILTER", "message": "入站时间和首响仅适用于会话"})
    if kind == "conversations":
        first_inbound = select(
            Message.conversation_id.label("conversation_id"), func.min(Message.created_at).label("first_inbound_at"),
        ).where(Message.batch_id == batch_id, Message.direction == "inbound").group_by(Message.conversation_id).subquery()
        first_outbound = select(
            Message.conversation_id.label("conversation_id"), func.min(Message.created_at).label("first_response_at"),
        ).join(first_inbound, first_inbound.c.conversation_id == Message.conversation_id).where(
            Message.batch_id == batch_id, Message.direction == "outbound", Message.status == "sent",
            Message.created_at >= first_inbound.c.first_inbound_at,
        ).group_by(Message.conversation_id).subquery()
        first_intent = select(AiRun.intent).where(
            AiRun.batch_id == batch_id, AiRun.conversation_id == Conversation.id,
        ).order_by(AiRun.created_at, AiRun.id).limit(1).scalar_subquery()
        closed = select(func.max(AuditLog.created_at)).where(
            AuditLog.batch_id == batch_id, AuditLog.resource_type == "conversation",
            AuditLog.action_type == "close_conversation", AuditLog.resource_id == Conversation.id,
        ).scalar_subquery()
        ticket = select(Ticket.id).where(Ticket.batch_id == batch_id, Ticket.source_type == "created",
            Ticket.conversation_id == Conversation.id, ticket_filter(actor)).exists()
        stmt = select(Conversation, Customer.name, Customer.tier, first_inbound.c.first_inbound_at,
                      first_outbound.c.first_response_at, first_intent.label("intent"), closed.label("closed_at"),
                      CustomerFeedback.rating, ticket.label("has_ticket")).select_from(Conversation).outerjoin(
            Customer, (Customer.batch_id == Conversation.batch_id) & (Customer.id == Conversation.customer_id),
        ).join(first_inbound, first_inbound.c.conversation_id == Conversation.id).outerjoin(
            first_outbound, first_outbound.c.conversation_id == Conversation.id,
        ).outerjoin(CustomerFeedback, (CustomerFeedback.batch_id == Conversation.batch_id)
                    & (CustomerFeedback.conversation_id == Conversation.id)).where(
            Conversation.batch_id == batch_id, conversation_filter(actor),
        )
        if start_at or end_at or hour is not None:
            inbound = select(Message.id).where(Message.batch_id == batch_id,
                Message.conversation_id == Conversation.id, Message.direction == "inbound")
            if start_at:
                inbound = inbound.where(Message.created_at >= start_at)
            if end_at:
                inbound = inbound.where(Message.created_at < end_at)
            if hour is not None:
                inbound = inbound.where(func.extract("hour", func.timezone(TIME_ZONE, Message.created_at)) == hour)
            stmt = stmt.where(inbound.exists())
        if response_bucket:
            seconds = func.extract("epoch", first_outbound.c.first_response_at - first_inbound.c.first_inbound_at)
            stmt = stmt.where({"under_1m": seconds < 60, "1_5m": (seconds >= 60) & (seconds < 300),
                               "5_15m": (seconds >= 300) & (seconds < 900), "over_15m": seconds >= 900,
                               "unresponded": seconds.is_(None)}[response_bucket])
        if channel:
            stmt = stmt.where(Conversation.channel == channel)
        if customer_tier:
            stmt = stmt.where(Customer.tier == customer_tier)
        if status:
            stmt = stmt.where(Conversation.status == status)
        if assignee:
            stmt = stmt.where(Conversation.assignee_id.is_(None) if assignee == "unassigned"
                              else Conversation.assignee_id == assignee)
        if intent:
            stmt = stmt.where(select(AiRun.id).where(AiRun.batch_id == batch_id,
                AiRun.conversation_id == Conversation.id, AiRun.intent == intent).exists())
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = db.scalar(count_stmt) or 0
        rows = db.execute(stmt.order_by(first_inbound.c.first_inbound_at.desc(), Conversation.id)
                          .offset(offset).limit(page_size)).all()
        items = [{
            "id": conversation.id, "customer_id": conversation.customer_id, "customer_name": name,
            "customer_tier": tier, "channel": conversation.channel, "status": conversation.status,
            "intent": row_intent, "first_message_at": first_at, "first_response_at": response_at,
            "assignee_id": conversation.assignee_id, "satisfaction": rating, "has_ticket": has_ticket,
            "first_response_seconds": (response_at - first_at).total_seconds() if response_at else None,
            "resolution_seconds": (closed_at - first_at).total_seconds()
                if conversation.status == "closed" and closed_at and closed_at >= first_at else None,
        } for conversation, name, tier, first_at, response_at, row_intent, closed_at, rating, has_ticket in rows]
    else:
        stmt = select(Ticket, Customer.name, Customer.tier, AiRun.intent).outerjoin(
            AiRun, (AiRun.batch_id == Ticket.batch_id) & (AiRun.message_id == Ticket.message_id),
        ).join(
            Customer, (Customer.batch_id == Ticket.batch_id) & (Customer.id == Ticket.customer_id),
        ).where(Ticket.batch_id == batch_id, Ticket.source_type == "created", ticket_filter(actor))
        event_at = Ticket.created_at
        if date_basis == "closed":
            event_at = select(func.min(TicketEvent.created_at)).where(
                TicketEvent.batch_id == batch_id, TicketEvent.ticket_id == Ticket.id,
                TicketEvent.to_status == "closed", TicketEvent.created_at <= actor.batch.clock_now,
            ).scalar_subquery()
            stmt = stmt.where(event_at.is_not(None))
        if start_at:
            stmt = stmt.where(event_at >= start_at)
        if end_at:
            stmt = stmt.where(event_at < end_at)
        if channel:
            stmt = stmt.where(Ticket.channel == channel)
        if customer_tier:
            stmt = stmt.where(Customer.tier == customer_tier)
        if status:
            stmt = stmt.where(Ticket.status == status)
        if assignee:
            stmt = stmt.where(Ticket.assigned_to.is_(None) if assignee == "unassigned"
                              else Ticket.assigned_to == assignee)
        if intent:
            stmt = stmt.where(AiRun.intent.is_(None) if intent == "unclassified" else AiRun.intent == intent)
        if sla:
            now = actor.batch.clock_now
            if sla == "due":
                stmt = stmt.where(Ticket.sla_due_at <= now)
            else:
                stmt = stmt.where(Ticket.status.not_in(["resolved", "closed"]))
                stmt = stmt.where(Ticket.sla_due_at < now) if sla == "overdue" else stmt.where(
                    Ticket.sla_due_at.between(now, now + timedelta(minutes=30)))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.execute(stmt.order_by(Ticket.created_at.desc(), Ticket.id).offset(offset).limit(page_size)).all()
        items = [{
            "id": ticket.id, "title": ticket.title or ticket.customer_text,
            "customer_id": ticket.customer_id, "customer_name": name, "customer_tier": tier,
            "channel": ticket.channel, "status": ticket.status, "priority": ticket.priority,
            "assignee_id": ticket.assigned_to, "created_at": ticket.created_at,
            "sla_due_at": ticket.sla_due_at, "intent": issue, "conversation_id": ticket.conversation_id,
        } for ticket, name, tier, issue in rows]
    return {"kind": kind, "items": items, "page": page, "page_size": page_size, "total": total,
            "filters": {"from": from_date, "to": to_date, "channel": channel,
                        "customer_tier": customer_tier, "status": status, "intent": intent, "assignee": assignee, "sla": sla,
                        "date_basis": date_basis, "hour": hour, "response_bucket": response_bucket}}


@router.get("/batches/{batch_id}/analytics/tickets", summary="查询工单状态与 SLA 分析")
def ticket_analytics(batch_id: UUID, actor: Actor = Depends(require("analytics:read")),
                     db: Session = Depends(get_db)) -> dict:
    now = actor.batch.clock_now
    today = now.astimezone(SHANGHAI).date()
    events = select(
        TicketEvent.ticket_id,
        func.min(TicketEvent.created_at).filter(TicketEvent.to_status == "resolved").label("resolved"),
        func.min(TicketEvent.created_at).filter(TicketEvent.to_status == "closed").label("closed"),
    ).where(TicketEvent.batch_id == batch_id, TicketEvent.created_at <= now).group_by(TicketEvent.ticket_id).subquery()
    stmt = select(Ticket.status, Ticket.created_at, Ticket.sla_due_at, Ticket.assigned_to,
                  events.c.resolved, events.c.closed, AiRun.intent).outerjoin(
        events, events.c.ticket_id == Ticket.id,
    ).outerjoin(AiRun, (AiRun.batch_id == Ticket.batch_id) & (AiRun.message_id == Ticket.message_id)).where(
        Ticket.batch_id == batch_id, Ticket.source_type == "created", ticket_filter(actor))
    statuses, created, closed = Counter(), Counter(), Counter()
    issues, owners = defaultdict(Counter), defaultdict(Counter)
    totals = Counter()
    for status, start, deadline, owner, resolution, closure, intent in db.execute(stmt):
        statuses[status] += 1
        created[start.astimezone(SHANGHAI).date()] += 1
        if closure:
            closed[closure.astimezone(SHANGHAI).date()] += 1
        done = status in {"resolved", "closed"}
        completed = resolution or closure
        for counts in (totals, issues[intent or "unclassified"], owners[owner or "unassigned"]):
            counts["count"] += 1
            if deadline <= now:
                counts["due"] += 1
                if done and completed and completed <= deadline:
                    counts["on_time"] += 1
            if done and completed:
                counts["resolved"] += 1
                counts["seconds"] += (completed - start).total_seconds()
        if not done:
            if deadline < now:
                totals["overdue"] += 1
            elif deadline <= now + timedelta(minutes=30):
                totals["soon"] += 1

    def stats(c):
        return {"count": c["count"], "due_count": c["due"], "resolved_count": c["resolved"],
                "on_time_resolved_count": c["on_time"],
                "on_time_resolution_rate": round(c["on_time"] / c["due"], 4) if c["due"] else None,
                "average_resolution_seconds": c["seconds"] / c["resolved"] if c["resolved"] else None}

    return {
        "batch_id": batch_id, **stats(totals),
        "status_counts": {status: statuses[status] for status in
                          ("pending", "assigned", "in_progress", "awaiting_customer", "resolved", "closed")},
        "overdue_count": totals["overdue"], "due_soon_count": totals["soon"],
        "by_issue": [{"intent": key, **stats(c)} for key, c in sorted(issues.items())],
        "by_owner": [{"assignee": key, **stats(c)} for key, c in sorted(owners.items())],
        "trend": [{"date": day, "created": created[day], "closed": closed[day]}
                  for day in (today - timedelta(days=i) for i in reversed(range(7)))],
        "calculated_at": now,
    }


@router.get("/batches/{batch_id}/analytics/conversations", summary="查询会话响应与渠道分析")
def conversation_analytics(batch_id: UUID, actor: Actor = Depends(require("analytics:read")),
                           db: Session = Depends(get_db)) -> dict:
    allowed = select(Conversation.id).where(Conversation.batch_id == batch_id, conversation_filter(actor))
    inbound = select(
        Message.conversation_id.label("conversation_id"), func.min(Message.created_at).label("first_inbound_at"),
    ).where(Message.batch_id == batch_id, Message.conversation_id.in_(allowed),
            Message.direction == "inbound").group_by(Message.conversation_id).subquery()
    response = select(
        Message.conversation_id.label("conversation_id"), func.min(Message.created_at).label("first_response_at"),
    ).join(inbound, inbound.c.conversation_id == Message.conversation_id).where(
        Message.batch_id == batch_id, Message.direction == "outbound", Message.status == "sent",
        Message.created_at >= inbound.c.first_inbound_at,
    ).group_by(Message.conversation_id).subquery()
    counts = db.execute(select(
        func.count(inbound.c.conversation_id), func.count(response.c.conversation_id),
        func.avg(func.extract("epoch", response.c.first_response_at - inbound.c.first_inbound_at)),
    ).select_from(inbound.outerjoin(response, response.c.conversation_id == inbound.c.conversation_id))).one()
    total = counts[0] or 0
    responded = counts[1] or 0
    average_seconds = float(counts[2]) if counts[2] is not None else None
    channels = db.execute(select(
        Conversation.channel, func.count(func.distinct(Conversation.id)),
    ).join(Message, (Message.batch_id == Conversation.batch_id)
            & (Message.conversation_id == Conversation.id)
            & (Message.direction == "inbound")).where(
        Conversation.batch_id == batch_id, Conversation.id.in_(allowed),
    ).group_by(Conversation.channel)).all()
    intents = db.execute(select(AiRun.intent, func.count(func.distinct(AiRun.conversation_id))).where(
        AiRun.batch_id == batch_id, AiRun.conversation_id.in_(allowed),
    ).group_by(AiRun.intent).order_by(func.count(func.distinct(AiRun.conversation_id)).desc(), AiRun.intent)).all()
    repeated = db.scalar(select(func.count()).select_from(
        select(Message.conversation_id).where(
            Message.batch_id == batch_id, Message.conversation_id.in_(allowed), Message.direction == "inbound",
        ).group_by(Message.conversation_id).having(func.count() > 1).subquery()
    )) or 0
    satisfaction = db.execute(select(
        func.count(CustomerFeedback.conversation_id), func.avg(CustomerFeedback.rating),
    ).where(CustomerFeedback.batch_id == batch_id,
             CustomerFeedback.conversation_id.in_(allowed))).one()
    local_hour = func.extract("hour", func.timezone(TIME_ZONE, Message.created_at))
    hourly = dict(db.execute(select(local_hour, func.count(func.distinct(Message.conversation_id))).where(
        Message.batch_id == batch_id, Message.conversation_id.in_(allowed), Message.direction == "inbound",
    ).group_by(local_hour)).all())
    seconds = func.extract("epoch", response.c.first_response_at - inbound.c.first_inbound_at)
    buckets = db.execute(select(
        func.count().filter(seconds < 60), func.count().filter((seconds >= 60) & (seconds < 300)),
        func.count().filter((seconds >= 300) & (seconds < 900)), func.count().filter(seconds >= 900),
    ).select_from(inbound.join(response, response.c.conversation_id == inbound.c.conversation_id))).one()
    response_buckets = dict(zip(("under_1m", "1_5m", "5_15m", "over_15m"), buckets, strict=True))
    response_buckets["unresponded"] = total - responded
    closed = select(AuditLog.resource_id, func.max(AuditLog.created_at).label("at")).where(
        AuditLog.batch_id == batch_id, AuditLog.resource_type == "conversation",
        AuditLog.action_type == "close_conversation",
    ).group_by(AuditLog.resource_id).subquery()
    resolution = db.scalar(select(func.avg(func.extract("epoch", closed.c.at - inbound.c.first_inbound_at)))
        .select_from(inbound.join(closed, closed.c.resource_id == inbound.c.conversation_id)
                     .join(Conversation, Conversation.id == inbound.c.conversation_id))
        .where(Conversation.batch_id == batch_id, Conversation.status == "closed",
               closed.c.at >= inbound.c.first_inbound_at))
    return {
        "batch_id": batch_id, "conversation_count": total,
        "responded_conversation_count": responded, "unresponded_conversation_count": total - responded,
        "average_first_response_seconds": average_seconds,
        "channel_counts": {channel: count for channel, count in channels},
        "intent_counts": [{"intent": intent, "count": count} for intent, count in intents],
        "repeated_consultation_count": repeated, "calculated_at": actor.batch.clock_now,
        "average_resolution_seconds": float(resolution) if resolution is not None else None,
        "hourly_counts": {str(hour): hourly.get(hour, 0) for hour in range(24)},
        "first_response_buckets": response_buckets,
        "satisfaction_count": satisfaction[0] or 0,
        "satisfaction_average": round(float(satisfaction[1]), 2) if satisfaction[1] is not None else None,
    }


@router.get("/batches/{batch_id}/analytics/ai-effectiveness", summary="统计人工审核的 AI 回复建议结果")
def ai_effectiveness(
    batch_id: UUID,
    from_date: date | None = Query(default=None, alias="from"),
    to_date: date | None = Query(default=None, alias="to"),
    actor: Actor = Depends(require("analytics:read")),
    db: Session = Depends(get_db),
) -> dict:
    from fastapi import HTTPException

    if from_date and to_date and (to_date < from_date or (to_date - from_date).days > 90):
        raise HTTPException(422, {"code": "INVALID_DATE_RANGE", "message": "AI 效果分析日期范围须为 1 至 91 天"})
    start_at = datetime.combine(from_date, time.min, tzinfo=SHANGHAI) if from_date else None
    end_at = datetime.combine(to_date + timedelta(days=1), time.min, tzinfo=SHANGHAI) if to_date else None
    allowed = select(Conversation.id).where(Conversation.batch_id == batch_id, conversation_filter(actor))
    run_stmt = select(AiRun).where(
        AiRun.batch_id == batch_id, AiRun.conversation_id.in_(allowed),
        AiRun.route.in_(["review", "handoff", "human_only"]), AiRun.original_reply_draft.is_not(None),
    )
    if start_at:
        run_stmt = run_stmt.where(AiRun.created_at >= start_at)
    if end_at:
        run_stmt = run_stmt.where(AiRun.created_at < end_at)
    runs = db.scalars(run_stmt).all()
    run_map = {item.id: item for item in runs}
    run_ids = list(run_map)
    if run_ids:
        sent_events = db.scalars(select(AuditLog).where(
            AuditLog.batch_id == batch_id, AuditLog.action_type == "send_reply",
            AuditLog.resource_type == "conversation",
            AuditLog.details["run_id"].as_string().in_(run_ids),
            # Older audit records did not always include a message id.
            (AuditLog.details["message_id"].astext.is_(None) |
             AuditLog.details["message_id"].astext.in_(select(Message.id).where(
                 Message.batch_id == batch_id, Message.direction == "outbound", Message.status == "sent",
             ))),
        )).all()
        rejected_events = db.scalars(select(AuditLog).where(
            AuditLog.batch_id == batch_id, AuditLog.action_type == "reject_reply_draft",
            AuditLog.resource_type == "ai_run", AuditLog.resource_id.in_(run_ids),
        )).all()
        edited_run_ids = set(db.scalars(select(AuditLog.resource_id).where(
            AuditLog.batch_id == batch_id, AuditLog.action_type == "save_reply_draft",
            AuditLog.resource_type == "ai_run", AuditLog.resource_id.in_(run_ids),
        )))
    else:
        sent_events, rejected_events, edited_run_ids = [], [], set()
    direct_ids, modified_ids, rejected_ids = set(), set(), set()
    for event in sent_events:
        run_id = str((event.details or {}).get("run_id", ""))
        run = run_map.get(run_id)
        if run is None:
            continue
        final_body = (event.details or {}).get("final_body")
        if run_id in edited_run_ids or final_body != run.original_reply_draft:
            modified_ids.add(run_id)
        else:
            direct_ids.add(run_id)
    for event in rejected_events:
        if event.resource_id in run_map:
            rejected_ids.add(event.resource_id)
    completed = direct_ids | modified_ids | rejected_ids
    total = len(completed)
    return {
        "completed_review_count": total,
        "directly_adopted_count": len(direct_ids),
        "modified_and_sent_count": len(modified_ids),
        "rejected_count": len(rejected_ids),
        "pending_review_count": max(0, len(run_map) - total),
        "direct_adoption_rate": round(len(direct_ids) / total, 4) if total else None,
        "modified_send_rate": round(len(modified_ids) / total, 4) if total else None,
        "rejection_rate": round(len(rejected_ids) / total, 4) if total else None,
        "window": {"from": from_date, "to": to_date},
        "calculated_at": actor.batch.clock_now,
    }


@router.get("/batches/{batch_id}/analytics/knowledge-effectiveness", summary="统计知识检索命中及降级情况")
def knowledge_effectiveness(
    batch_id: UUID,
    from_date: date | None = Query(default=None, alias="from"),
    to_date: date | None = Query(default=None, alias="to"),
    actor: Actor = Depends(require("analytics:read")),
    db: Session = Depends(get_db),
) -> dict:
    from fastapi import HTTPException

    if from_date and to_date and (to_date < from_date or (to_date - from_date).days > 90):
        raise HTTPException(422, {"code": "INVALID_DATE_RANGE", "message": "知识效果分析日期范围须为 1 至 91 天"})
    start_at = datetime.combine(from_date, time.min, tzinfo=SHANGHAI) if from_date else None
    end_at = datetime.combine(to_date + timedelta(days=1), time.min, tzinfo=SHANGHAI) if to_date else None
    allowed = select(Conversation.id).where(Conversation.batch_id == batch_id, conversation_filter(actor))
    stmt = select(AiRun).where(
        AiRun.batch_id == batch_id, AiRun.conversation_id.in_(allowed),
    )
    if start_at:
        stmt = stmt.where(AiRun.created_at >= start_at)
    if end_at:
        stmt = stmt.where(AiRun.created_at < end_at)
    runs = [run for run in db.scalars(stmt) if "knowledge" in (run.required_queries or [])]
    run_map = {run.id: run for run in runs}
    events = db.scalars(select(TraceEvent).where(
        TraceEvent.batch_id == batch_id, TraceEvent.run_id.in_(run_map), TraceEvent.node == "query",
    )).all() if run_map else []
    event_by_run = {event.run_id: event for event in events}
    hit_count = degraded_count = measured_count = unknown_count = 0
    staff_hit_count = staff_count = 0
    rerank = {"applied": 0, "fallback": 0, "skipped": 0}
    timings = {}
    rerank_times = []
    vector_calls = vector_fallbacks = 0
    by_intent: dict[str, dict[str, int]] = {}
    for run in runs:
        event = event_by_run.get(run.id)
        summary = (event.output_summary or {}) if event else {}
        knowledge_items = [item for item in (summary.get("results") or []) if item.get("kind") == "knowledge"]
        if not knowledge_items:
            unknown_count += 1
            continue
        measured_count += 1
        hit = any(item.get("status") == "ok" and item.get("visibility", "public") != "internal" for item in knowledge_items)
        staff_hit = any(item.get("status") == "ok" and item.get("visibility") == "internal" for item in knowledge_items)
        details = summary.get("knowledge") or {}
        degraded = bool(details.get("degraded"))
        if run.intent == "quality":
            staff_count += 1
        if details.get("vector_requested"):
            vector_calls += 1
            vector_fallbacks += int(degraded)
        status = details.get("rerank_status")
        if status in rerank:
            rerank[status] += 1
            if status != "skipped" and details.get("rerank_ms") is not None:
                rerank_times.append(details["rerank_ms"])
        if details.get("search_ms") is not None:
            timings.setdefault(details["search_mode"], []).append(details["search_ms"])
        hit_count += int(hit)
        staff_hit_count += int(staff_hit)
        degraded_count += int(degraded)
        group = by_intent.setdefault(run.intent, {"queries": 0, "hits": 0, "degraded": 0})
        group["queries"] += 1
        group["hits"] += int(hit)
        group["degraded"] += int(degraded)
    # Use the send audit as the denominator, including replies with no final citation.
    sent = select(Message.id).where(
        Message.batch_id == batch_id, Message.conversation_id.in_(allowed),
        Message.direction == "outbound", Message.status == "sent",
    )
    if start_at:
        sent = sent.where(Message.created_at >= start_at)
    if end_at:
        sent = sent.where(Message.created_at < end_at)
    sent_ids = set(db.scalars(sent))
    draft_runs = select(KnowledgeCitation.run_id).where(
        KnowledgeCitation.batch_id == batch_id, KnowledgeCitation.draft_used,
        KnowledgeCitation.purpose == "customer",
    )
    reviews = db.scalars(select(AuditLog.details).where(
        AuditLog.batch_id == batch_id, AuditLog.action_type == "send_reply",
        AuditLog.result == "succeeded", AuditLog.resource_id.in_(allowed),
        AuditLog.details["run_id"].astext.in_(draft_runs),
    ))
    reviewed = {item["message_id"]: item["run_id"] for item in reviews if item.get("message_id") in sent_ids}
    adopted = set()
    version_messages = {}
    for message_id, version, run_id, used in db.execute(select(
        MessageKnowledgeRef.outbound_message_id, KnowledgeCitation.version_id,
        KnowledgeCitation.run_id, KnowledgeCitation.draft_used,
    ).join_from(MessageKnowledgeRef, KnowledgeCitation).where(
        MessageKnowledgeRef.batch_id == batch_id, MessageKnowledgeRef.outbound_message_id.in_(sent),
        KnowledgeCitation.purpose == "customer",
    )):
        version_messages.setdefault(version, set()).add(message_id)
        if used and run_id and reviewed.get(message_id) == run_id:
            adopted.add(message_id)
    usage = [{"version_id": key, "message_count": len(ids)} for key, ids in sorted(version_messages.items())]
    denominator = len(reviewed)
    attempts = rerank["applied"] + rerank["fallback"]

    def latency(samples):
        from math import ceil
        values = sorted(samples)
        return {"count": len(values), **{
            f"p{percent}_ms": values[ceil(len(values) * percent / 100) - 1] if values else None
            for percent in (50, 95)
        }}

    return {
        "query_count": len(runs), "measured_query_count": measured_count, "unknown_query_count": unknown_count,
        "hit_count": hit_count, "miss_count": measured_count - hit_count,
        "hit_rate": round(hit_count / measured_count, 4) if measured_count else None,
        "degraded_query_count": degraded_count,
        "public_hit_count": hit_count,
        "staff_hit_count": staff_hit_count,
        "staff_query_count": staff_count,
        "staff_hit_rate": round(staff_hit_count / staff_count, 4) if staff_count else None,
        "search_latency": {key: latency(values) for key, values in timings.items()},
        "vector_degraded_rate": round(vector_fallbacks / vector_calls, 4) if vector_calls else None,
        "rerank": {**rerank, **latency(rerank_times),
                   "fallback_rate": round(rerank["fallback"] / attempts, 4) if attempts else None},
        "draft_citation_adoption_rate": round(len(adopted) / denominator, 4) if denominator else None,
        "draft_citation_adoption_count": len(adopted),
        "draft_citation_send_count": denominator,
        "version_usage": usage,
        "by_intent": [{"intent": intent, **counts,
                       "hit_rate": round(counts["hits"] / counts["queries"], 4) if counts["queries"] else None}
                      for intent, counts in sorted(by_intent.items())],
        "window": {"from": from_date, "to": to_date},
        "calculated_at": actor.batch.clock_now,
    }


def _inclusive_end(value: object) -> object:
    # A date alone includes the full Shanghai day. Explicit midnight stays midnight.
    if isinstance(value, str) and len(value) == 10 and value[4] == value[7] == "-":
        return datetime.combine(date.fromisoformat(value), time.max, SHANGHAI)
    return value


@router.get("/batches/{batch_id}/analytics/overview", summary="查询演示批次运营概览")
def overview(
    batch_id: UUID,
    from_time: datetime | None = Query(default=None, alias="from"),
    to_time: Annotated[datetime | None, BeforeValidator(_inclusive_end), Query(alias="to")] = None,
    actor: Actor = Depends(require("analytics:read")), db: Session = Depends(get_db),
) -> dict:
    batch = actor.batch
    allowed = select(Conversation.id).where(Conversation.batch_id == batch_id, conversation_filter(actor))
    ticket_stmt = select(Ticket).where(Ticket.batch_id == batch_id, Ticket.source_type == "created", ticket_filter(actor))
    message_filters = [Message.batch_id == batch_id, Message.conversation_id.in_(allowed), Message.direction == "inbound"]
    ai_filters = [AiRun.batch_id == batch_id, AiRun.conversation_id.in_(allowed)]
    if from_time:
        from_time = shanghai_time(from_time)
        message_filters.append(Message.created_at >= from_time)
        ai_filters.append(AiRun.created_at >= from_time)
        ticket_stmt = ticket_stmt.where(Ticket.created_at >= from_time)
    if to_time:
        to_time = shanghai_time(to_time)
        message_filters.append(Message.created_at <= to_time)
        ai_filters.append(AiRun.created_at <= to_time)
        ticket_stmt = ticket_stmt.where(Ticket.created_at <= to_time)
    conversation_count = db.scalar(select(func.count(func.distinct(Message.conversation_id))).where(*message_filters)) or 0
    eligible_ai = (
        select(AiRun.conversation_id)
        .where(*ai_filters)
        .where(
            select(Message.id)
            .where(*message_filters, Message.conversation_id == AiRun.conversation_id)
            .exists()
        )
        .distinct()
        .subquery()
    )
    ai_session_count = db.scalar(select(func.count()).select_from(eligible_ai)) or 0
    eligible_ids = select(eligible_ai.c.conversation_id)
    outbound_filters = [
        Message.batch_id == batch_id, Message.direction == "outbound", Message.status == "sent",
        Message.id.like("%-AI"), Message.conversation_id.in_(eligible_ids),
    ]
    takeover_filters = [
        AuditLog.batch_id == batch_id, AuditLog.resource_type == "conversation",
        AuditLog.action_type == "takeover", AuditLog.resource_id.in_(eligible_ids),
    ]
    if from_time:
        outbound_filters.append(Message.created_at >= from_time)
        takeover_filters.append(AuditLog.created_at >= from_time)
    if to_time:
        outbound_filters.append(Message.created_at <= to_time)
        takeover_filters.append(AuditLog.created_at <= to_time)
    auto_count = db.scalar(select(func.count(func.distinct(Message.conversation_id))).where(*outbound_filters)) or 0
    human_count = db.scalar(select(func.count(func.distinct(AuditLog.resource_id))).where(*takeover_filters)) or 0
    ticket_count = db.scalar(select(func.count()).select_from(ticket_stmt.subquery())) or 0
    cost = {}
    if "cost:read" in actor.grants:
        run_subquery = select(AiRun).where(*ai_filters).subquery()
        estimated_cost_cny = db.scalar(select(func.coalesce(func.sum(run_subquery.c.estimated_cost_cny), 0))) or 0
        unpriced_calls = 0
        legacy_usd_calls = 0
        for raw_metadata, legacy_cost in db.execute(select(run_subquery.c.model_metadata, run_subquery.c.estimated_cost).execution_options(yield_per=100)):
            metadata = raw_metadata or {}
            attempted = [call for call in metadata.get("calls", []) if call.get("attempted")]
            if metadata.get("currency") == "CNY":
                unpriced_calls += max(int(metadata.get("unpriced_call_count", 0)), sum(1 for call in attempted if call.get("estimated_cost_cny") is None))
            else:
                legacy_usd_calls += max(len(attempted), 1 if legacy_cost else 0)
        input_tokens = db.scalar(select(func.coalesce(func.sum(run_subquery.c.input_tokens), 0))) or 0
        output_tokens = db.scalar(select(func.coalesce(func.sum(run_subquery.c.output_tokens), 0))) or 0
        cost = {
            "estimated_cost_cny": float(estimated_cost_cny),
            "currency": "CNY",
            "cost_is_complete": unpriced_calls == 0 and legacy_usd_calls == 0,
            "unpriced_call_count": unpriced_calls,
            "legacy_usd_call_count": legacy_usd_calls,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
    clock_now = to_time or batch.clock_now
    return {
        "batch_id": batch_id,
        "window": {"from": from_time or shanghai_time(batch.initial_time), "to": clock_now},
        "metrics": {
            "conversation_count": conversation_count,
            "auto_reply_rate": round(auto_count / ai_session_count, 4) if ai_session_count else 0,
            "human_takeover_rate": round(human_count / ai_session_count, 4) if ai_session_count else 0,
            "ai_processed_conversation_count": ai_session_count,
            "auto_reply_conversation_count": auto_count,
            "human_takeover_conversation_count": human_count,
            "tickets_created": ticket_count,
            **cost,
        },
        "calculated_at": clock_now,
        "excluded": ["preview", "evaluation", "other_batches"] if batch.purpose == "demo" else ["non_demo_batch"],
    }


@router.get("/batches/{batch_id}/costs", summary="查询成本汇总，仅管理层可访问")
def costs(batch_id: UUID, actor: Actor = Depends(require("cost:read")),
          db: Session = Depends(get_db)) -> dict:
    from app.core.config import get_settings
    from app.services.model_budget import snapshot
    from app.services.model_library import resolve_models

    data = overview(batch_id, from_time=None, to_time=None, actor=actor, db=db)
    metrics = data["metrics"]
    estimated = float(metrics.get("estimated_cost_cny", 0))
    runs = db.scalars(select(AiRun).where(AiRun.batch_id == batch_id)).all()
    model_call_count = priced_call_count = usage_unknown_call_count = pricing_unconfigured_call_count = 0
    cached_input_tokens = 0
    input_cost_cny = cached_input_cost_cny = output_cost_cny = Decimal(0)
    for run in runs:
        metadata = run.model_metadata or {}
        for call in metadata.get("calls", []):
            if not call.get("attempted"):
                continue
            model_call_count += 1
            if not call.get("usage_known"):
                usage_unknown_call_count += 1
                continue
            call_input = max(0, int(call.get("input_tokens") or 0))
            call_cached = min(call_input, max(0, int(call.get("cached_input_tokens") or 0)))
            call_output = max(0, int(call.get("output_tokens") or 0))
            cached_input_tokens += call_cached
            prices = call.get("price_snapshot") or {}
            input_price = prices.get("input_cny_per_million")
            cached_price = prices.get("cached_input_cny_per_million")
            output_price = prices.get("output_cny_per_million")
            if input_price is None or output_price is None or (call_cached and cached_price is None):
                pricing_unconfigured_call_count += 1
                continue
            input_cost_cny += Decimal(call_input - call_cached) * Decimal(str(input_price)) / Decimal(1_000_000)
            cached_input_cost_cny += Decimal(call_cached) * Decimal(str(cached_price or 0)) / Decimal(1_000_000)
            output_cost_cny += Decimal(call_output) * Decimal(str(output_price)) / Decimal(1_000_000)
            priced_call_count += 1
    # The batch mode can differ from the mode of historical calls in that batch.
    # Until supplier invoices are stored, any externally attempted call remains pending.
    pending = estimated if model_call_count else 0.0
    return {
        "estimated_cny": estimated,
        "billed_cny": None,
        "pending_reconciliation_cny": pending,
        "mode": actor.batch.mode,
        "currency": "CNY",
        "input_tokens": int(metrics.get("input_tokens", 0)),
        "cached_input_tokens": cached_input_tokens,
        "output_tokens": int(metrics.get("output_tokens", 0)),
        "model_call_count": model_call_count,
        "priced_call_count": priced_call_count,
        "usage_unknown_call_count": usage_unknown_call_count,
        "pricing_unconfigured_call_count": pricing_unconfigured_call_count,
        "input_cost_cny": str(input_cost_cny),
        "cached_input_cost_cny": str(cached_input_cost_cny),
        "output_cost_cny": str(output_cost_cny),
        "cost_is_complete": metrics.get("cost_is_complete", True),
        "unpriced_call_count": metrics.get("unpriced_call_count", 0),
        "legacy_usd_call_count": metrics.get("legacy_usd_call_count", 0),
        **snapshot(resolve_models(db, batch_id, get_settings()).deepseek_rolling_budget_cny),
    }


@router.get("/batches/{batch_id}/analytics/ai-daily", summary="按日查询 AI 服务质量、用量和人民币估算")
def ai_daily(batch_id: UUID, days: Literal["7", "14"] = "7",
             actor: Actor = Depends(require("cost:read")), db: Session = Depends(get_db)) -> dict:
    from app.services.ai_daily import daily_report

    return daily_report(db, actor, int(days))


@router.get("/batches/{batch_id}/analytics/trends", summary="查询演示批次日趋势")
def trends(
    batch_id: UUID, metric: str = "conversations",
    from_date: date | None = Query(default=None, alias="from"),
    to_date: date | None = Query(default=None, alias="to"),
    actor: Actor = Depends(require("analytics:read")), db: Session = Depends(get_db),
) -> dict:
    batch = actor.batch
    allowed = select(Conversation.id).where(Conversation.batch_id == batch_id, conversation_filter(actor))
    end_day = to_date or shanghai_time(batch.clock_now).date()
    start_day = from_date or max(shanghai_time(batch.initial_time).date(), end_day - timedelta(days=6))
    if end_day < start_day or (end_day - start_day).days > 90:
        from fastapi import HTTPException
        raise HTTPException(422, {"code": "INVALID_TREND_RANGE", "message": "趋势日期范围须为 1 至 91 天"})
    start_at = datetime.combine(start_day, time.min, tzinfo=SHANGHAI)
    end_at = datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=SHANGHAI)
    if metric == "conversations":
        grouped_day = func.date(func.timezone(TIME_ZONE, Message.created_at))
        stmt = select(grouped_day.label("day"), func.count(func.distinct(Message.conversation_id))).where(
            Message.batch_id == batch_id, Message.conversation_id.in_(allowed), Message.direction == "inbound",
            Message.created_at >= start_at, Message.created_at < end_at,
        ).group_by(grouped_day)
    elif metric == "runs":
        grouped_day = func.date(func.timezone(TIME_ZONE, AiRun.created_at))
        stmt = select(grouped_day.label("day"), func.count()).where(
            AiRun.batch_id == batch_id, AiRun.conversation_id.in_(allowed),
            AiRun.created_at >= start_at, AiRun.created_at < end_at,
        ).group_by(grouped_day)
    elif metric == "tickets":
        grouped_day = func.date(func.timezone(TIME_ZONE, Ticket.created_at))
        stmt = select(grouped_day.label("day"), func.count()).where(
            Ticket.batch_id == batch_id, Ticket.source_type == "created", ticket_filter(actor),
            Ticket.created_at >= start_at, Ticket.created_at < end_at,
        ).group_by(grouped_day)
    else:
        from fastapi import HTTPException
        raise HTTPException(422, {"code": "INVALID_TREND_METRIC", "message": "不支持的趋势指标"})
    values = {day.isoformat(): value for day, value in db.execute(stmt)}
    items = [{"date": (start_day + timedelta(days=offset)).isoformat(),
              "value": values.get((start_day + timedelta(days=offset)).isoformat(), 0)}
             for offset in range((end_day - start_day).days + 1)]
    return {"batch_id": batch_id, "metric": metric, "granularity": "day",
            "window": {"from": start_day.isoformat(), "to": end_day.isoformat()}, "items": items}


@router.get("/batches/{batch_id}/analytics/compare", summary="比较连续两个等长运营周期")
def compare_periods(
    batch_id: UUID,
    from_date: date = Query(alias="from"),
    to_date: date = Query(alias="to"),
    actor: Actor = Depends(require("analytics:read")),
    db: Session = Depends(get_db),
) -> dict:
    from fastapi import HTTPException

    days = (to_date - from_date).days + 1
    if days < 1 or days > 91:
        raise HTTPException(422, {"code": "INVALID_COMPARE_RANGE", "message": "比较周期须为 1 至 91 天"})
    current_start = datetime.combine(from_date, time.min, tzinfo=SHANGHAI)
    current_end = datetime.combine(to_date + timedelta(days=1), time.min, tzinfo=SHANGHAI) - timedelta(microseconds=1)
    previous_start = current_start - timedelta(days=days)
    previous_end = current_start - timedelta(microseconds=1)
    current = overview(batch_id, current_start, current_end, actor, db)["metrics"]
    previous = overview(batch_id, previous_start, previous_end, actor, db)["metrics"]
    keys = ("conversation_count", "ai_processed_conversation_count", "auto_reply_conversation_count",
            "human_takeover_conversation_count", "tickets_created", "estimated_cost_cny")
    changes = {}
    for key in keys:
        if key not in current or key not in previous:
            continue
        old, new = previous[key], current[key]
        changes[key] = {
            "current": new, "previous": old, "difference": new - old,
            "change_rate": (new - old) / old if old else None,
        }
    return {
        "batch_id": batch_id,
        "current_window": {"from": from_date, "to": to_date},
        "previous_window": {"from": previous_start.date(), "to": previous_end.date()},
        "changes": changes,
        "calculated_at": actor.batch.clock_now,
    }


@router.get("/batches/{batch_id}/analytics/customers", summary="查询授权客户的服务分析")
def customer_analytics(
    batch_id: UUID,
    from_date: date | None = Query(default=None, alias="from"),
    to_date: date | None = Query(default=None, alias="to"),
    channel: str | None = None,
    customer_tier: str | None = None,
    page: int = 1,
    page_size: int = 20,
    actor: Actor = Depends(require("analytics:read")),
    db: Session = Depends(get_db),
) -> dict:
    from fastapi import HTTPException

    if page < 1 or page_size < 1 or page_size > 100:
        raise HTTPException(422, {"code": "INVALID_PAGINATION", "message": "分页参数无效"})
    if from_date and to_date and (to_date < from_date or (to_date - from_date).days > 90):
        raise HTTPException(422, {"code": "INVALID_DATE_RANGE", "message": "客户分析日期范围须为 1 至 91 天"})
    if customer_tier and customer_tier not in {"key", "standard", "new"}:
        raise HTTPException(422, {"code": "INVALID_CUSTOMER_TIER", "message": "客户等级无效"})
    start_at = datetime.combine(from_date, time.min, tzinfo=SHANGHAI) if from_date else None
    end_at = datetime.combine(to_date + timedelta(days=1), time.min, tzinfo=SHANGHAI) if to_date else None

    scoped_conversations = select(Conversation.id).where(
        Conversation.batch_id == batch_id, Conversation.customer_id == Customer.id,
        conversation_filter(actor),
    ).correlate(Customer)
    conversation_count_query = select(func.count(Conversation.id)).where(
        Conversation.batch_id == batch_id, Conversation.customer_id == Customer.id,
        conversation_filter(actor),
    ).correlate(Customer)
    if channel:
        scoped_conversations = scoped_conversations.where(Conversation.channel == channel)
        conversation_count_query = conversation_count_query.where(Conversation.channel == channel)
    if start_at:
        scoped_conversations = scoped_conversations.where(Conversation.last_message_at >= start_at)
        conversation_count_query = conversation_count_query.where(Conversation.last_message_at >= start_at)
    if end_at:
        scoped_conversations = scoped_conversations.where(Conversation.last_message_at < end_at)
        conversation_count_query = conversation_count_query.where(Conversation.last_message_at < end_at)

    conversation_count = conversation_count_query.scalar_subquery()
    last_service_at = select(func.max(Conversation.last_message_at)).where(
        Conversation.batch_id == batch_id, Conversation.customer_id == Customer.id,
        Conversation.id.in_(scoped_conversations),
    ).scalar_subquery()
    open_ticket_query = select(func.count(Ticket.id)).where(
        Ticket.batch_id == batch_id, Ticket.customer_id == Customer.id, ticket_filter(actor),
        Ticket.source_type == "created", Ticket.status.notin_(["resolved", "closed"]),
    ).correlate(Customer)
    overdue_ticket_query = select(func.count(Ticket.id)).where(
        Ticket.batch_id == batch_id, Ticket.customer_id == Customer.id, ticket_filter(actor),
        Ticket.source_type == "created",
        Ticket.status.in_(["pending", "assigned", "in_progress", "awaiting_customer"]),
        Ticket.sla_due_at < actor.batch.clock_now,
    ).correlate(Customer)
    if start_at:
        open_ticket_query = open_ticket_query.where(Ticket.created_at >= start_at)
        overdue_ticket_query = overdue_ticket_query.where(Ticket.created_at >= start_at)
    if end_at:
        open_ticket_query = open_ticket_query.where(Ticket.created_at < end_at)
        overdue_ticket_query = overdue_ticket_query.where(Ticket.created_at < end_at)
    open_ticket_count = open_ticket_query.scalar_subquery()
    overdue_ticket_count = overdue_ticket_query.scalar_subquery()
    order_count = select(func.count()).where(
        CustomerOrder.batch_id == batch_id, CustomerOrder.customer_id == Customer.id,
    ).scalar_subquery()
    order_quantity = select(func.coalesce(func.sum(CustomerOrder.quantity_m), 0)).where(
        CustomerOrder.batch_id == batch_id, CustomerOrder.customer_id == Customer.id,
    ).scalar_subquery()
    feedback_count = select(func.count(CustomerFeedback.conversation_id)).where(
        CustomerFeedback.batch_id == batch_id, CustomerFeedback.customer_id == Customer.id,
        CustomerFeedback.conversation_id.in_(scoped_conversations),
    ).scalar_subquery()
    satisfaction = select(func.avg(CustomerFeedback.rating)).where(
        CustomerFeedback.batch_id == batch_id, CustomerFeedback.customer_id == Customer.id,
        CustomerFeedback.conversation_id.in_(scoped_conversations),
    ).scalar_subquery()
    stmt = select(Customer.id, Customer.name, Customer.tier, conversation_count.label("conversation_count"),
                  last_service_at.label("last_service_at"), open_ticket_count.label("open_ticket_count"),
                  overdue_ticket_count.label("overdue_ticket_count"), order_count.label("order_count"),
                  order_quantity.label("order_quantity_m"), feedback_count.label("feedback_count"),
                  satisfaction.label("satisfaction_average")).where(Customer.batch_id == batch_id)
    if customer_tier:
        stmt = stmt.where(Customer.tier == customer_tier)
    stmt = stmt.where((conversation_count > 0) | (open_ticket_count > 0))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(last_service_at.desc().nullslast(), Customer.name)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {
        "items": [{
            "customer_id": row.id, "name": row.name, "tier": row.tier,
            "conversation_count": row.conversation_count, "last_service_at": row.last_service_at,
            "open_ticket_count": row.open_ticket_count, "overdue_ticket_count": row.overdue_ticket_count,
            "order_count": row.order_count, "order_quantity_m": float(row.order_quantity_m),
            "satisfaction_count": row.feedback_count,
            "satisfaction_average": round(float(row.satisfaction_average), 2) if row.satisfaction_average is not None else None,
        } for row in rows],
        "page": page, "page_size": page_size, "total": total,
        "filters": {"from": from_date, "to": to_date, "channel": channel, "customer_tier": customer_tier},
    }


@router.get("/batches/{batch_id}/audit-logs", summary="查询人工操作审计记录")
def audit_logs(
    batch_id: UUID,
    resource_type: str | None = None,
    resource_id: str | None = None,
    page: int = 1,
    page_size: int = 50,
    actor: Actor = Depends(require("audit:read")), db: Session = Depends(get_db),
) -> dict:
    if page < 1 or page_size < 1 or page_size > 100:
        from fastapi import HTTPException
        raise HTTPException(422, detail={"code": "INVALID_PAGINATION", "message": "分页参数无效"})
    stmt = select(AuditLog).where(AuditLog.batch_id == batch_id)
    if resource_type:
        stmt = stmt.where(AuditLog.resource_type == resource_type)
    if resource_id:
        stmt = stmt.where(AuditLog.resource_id == resource_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(AuditLog.created_at.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return {
        "items": [{
            "audit_id": str(row.id), "action_id": row.action_id, "actor_id": row.actor_id,
            "actor_role": row.actor_role, "action_type": row.action_type,
            "resource_type": row.resource_type, "resource_id": row.resource_id,
            "result": row.result, "details": row.details, "created_at": row.created_at,
        } for row in rows],
        "page": page, "page_size": page_size, "total": total,
    }
