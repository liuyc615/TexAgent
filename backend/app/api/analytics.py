from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import AiRun, AuditLog, Conversation, DemoBatch, Ticket
from app.db.session import get_db

router = APIRouter(tags=["Analytics"])


def batch_or_404(db: Session, batch_id: UUID) -> DemoBatch:
    batch = db.get(DemoBatch, batch_id)
    if batch is None:
        from fastapi import HTTPException
        raise HTTPException(404, detail={"code": "BATCH_NOT_FOUND", "message": "演示批次不存在"})
    return batch


@router.get("/batches/{batch_id}/analytics/overview", summary="查询演示批次运营概览")
def overview(
    batch_id: UUID,
    from_time: datetime | None = Query(default=None, alias="from"),
    to_time: datetime | None = Query(default=None, alias="to"),
    db: Session = Depends(get_db),
) -> dict:
    batch = batch_or_404(db, batch_id)
    conv_stmt = select(Conversation).where(Conversation.batch_id == batch_id)
    run_stmt = select(AiRun).where(AiRun.batch_id == batch_id)
    ticket_stmt = select(Ticket).where(Ticket.batch_id == batch_id, Ticket.source_type == "created")
    if from_time:
        conv_stmt = conv_stmt.where(Conversation.created_at >= from_time)
        run_stmt = run_stmt.where(AiRun.created_at >= from_time)
        ticket_stmt = ticket_stmt.where(Ticket.created_at >= from_time)
    if to_time:
        conv_stmt = conv_stmt.where(Conversation.created_at <= to_time)
        run_stmt = run_stmt.where(AiRun.created_at <= to_time)
        ticket_stmt = ticket_stmt.where(Ticket.created_at <= to_time)
    conversation_count = db.scalar(select(func.count()).select_from(conv_stmt.subquery())) or 0
    auto_count = db.scalar(select(func.count()).select_from(run_stmt.where(AiRun.route == "auto").subquery())) or 0
    human_count = db.scalar(select(func.count()).select_from(run_stmt.where(AiRun.route.in_(["review", "handoff", "human_only"])).subquery())) or 0
    ticket_count = db.scalar(select(func.count()).select_from(ticket_stmt.subquery())) or 0
    run_subquery = run_stmt.subquery()
    estimated_cost = db.scalar(select(func.coalesce(func.sum(run_subquery.c.estimated_cost), 0)).select_from(run_subquery)) or 0
    unpriced_calls = db.scalar(select(func.coalesce(func.sum(run_subquery.c.model_metadata["unpriced_call_count"].as_integer()), 0))) or 0
    input_tokens = db.scalar(select(func.coalesce(func.sum(run_subquery.c.input_tokens), 0))) or 0
    output_tokens = db.scalar(select(func.coalesce(func.sum(run_subquery.c.output_tokens), 0))) or 0
    clock_now = to_time or batch.initial_time
    return {
        "batch_id": batch_id,
        "window": {"from": from_time or batch.initial_time, "to": clock_now},
        "metrics": {
            "conversation_count": conversation_count,
            "auto_reply_rate": round(auto_count / conversation_count, 4) if conversation_count else 0,
            "human_takeover_rate": round(human_count / conversation_count, 4) if conversation_count else 0,
            "tickets_created": ticket_count,
            "estimated_cost_usd": float(estimated_cost),
            "cost_is_complete": unpriced_calls == 0,
            "unpriced_call_count": unpriced_calls,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        },
        "calculated_at": clock_now,
        "excluded": ["preview", "evaluation", "other_batches"] if batch.purpose == "demo" else ["non_demo_batch"],
    }


@router.get("/batches/{batch_id}/analytics/trends", summary="查询演示批次日趋势")
def trends(batch_id: UUID, metric: str = "conversations", db: Session = Depends(get_db)) -> dict:
    batch = batch_or_404(db, batch_id)
    conversation_count = db.scalar(select(func.count()).where(Conversation.batch_id == batch_id)) or 0
    run_count = db.scalar(select(func.count()).where(AiRun.batch_id == batch_id)) or 0
    ticket_count = db.scalar(select(func.count()).where(Ticket.batch_id == batch_id, Ticket.source_type == "created")) or 0
    values = {"conversations": conversation_count, "runs": run_count, "tickets": ticket_count}
    return {"batch_id": batch_id, "metric": metric, "granularity": "day", "items": [{"date": batch.initial_time.date(), "value": values.get(metric, 0)}]}


@router.get("/batches/{batch_id}/audit-logs", summary="查询人工操作审计记录")
def audit_logs(
    batch_id: UUID,
    resource_type: str | None = None,
    resource_id: str | None = None,
    page: int = 1,
    page_size: int = 50,
    db: Session = Depends(get_db),
) -> dict:
    batch_or_404(db, batch_id)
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
