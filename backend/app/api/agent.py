from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import AiRun, Conversation, DemoBatch, Message, TraceEvent
from app.db.session import get_db
from app.services.agent_workflow import run_message, run_response

router = APIRouter(tags=["AI workflow and traces"])


@router.get("/ai/config", summary="查询脱敏的模型配置状态，不触发付费调用")
def ai_config() -> dict:
    settings = get_settings()
    has_key = bool(settings.deepseek_api_key.get_secret_value().strip())
    return {
        "ai_mode": settings.ai_mode,
        "provider": "deepseek" if settings.ai_mode == "live" else "mock",
        "model": settings.deepseek_model if settings.ai_mode == "live" else None,
        "has_api_key": has_key,
        "configured": settings.ai_mode == "live" and has_key,
        "connectivity_verified": False,
        "understanding_enabled": settings.deepseek_enable_understanding,
        "timeout_seconds": settings.deepseek_timeout_seconds,
        "generated_replies_require_review": True,
        "business_data_source": "synthetic",
        "billing_currency": "USD",
        "pricing_configured": settings.deepseek_input_cost_per_million is not None and settings.deepseek_output_cost_per_million is not None,
    }


def batch_or_404(db: Session, batch_id: UUID) -> DemoBatch:
    batch = db.get(DemoBatch, batch_id)
    if batch is None:
        raise HTTPException(404, detail={"code": "BATCH_NOT_FOUND", "message": "演示批次不存在"})
    return batch


@router.post("/batches/{batch_id}/messages/{message_id}/runs", summary="按配置执行 LangGraph 工作流")
def execute_run(batch_id: UUID, message_id: str, db: Session = Depends(get_db)) -> dict:
    batch = batch_or_404(db, batch_id)
    message = db.get(Message, (batch_id, message_id))
    if message is None or message.direction != "inbound":
        raise HTTPException(404, detail={"code": "INBOUND_MESSAGE_NOT_FOUND", "message": "入站消息不存在"})
    conversation = db.get(Conversation, (batch_id, message.conversation_id))
    if conversation is None:
        raise HTTPException(404, detail={"code": "CONVERSATION_NOT_FOUND", "message": "会话不存在"})
    existing = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.message_id == message_id))
    run = run_message(db, batch, message, conversation)
    return {**run_response(run), "duplicate": existing is not None}


@router.get("/batches/{batch_id}/runs/{run_id}", summary="查询 AI 运行结果")
def get_run(batch_id: UUID, run_id: str, db: Session = Depends(get_db)) -> dict:
    batch_or_404(db, batch_id)
    run = db.get(AiRun, (batch_id, run_id))
    if run is None:
        raise HTTPException(404, detail={"code": "AI_RUN_NOT_FOUND", "message": "AI 运行记录不存在"})
    return run_response(run)


@router.get("/batches/{batch_id}/traces/{trace_id}", summary="按节点顺序查询 Trace")
def get_trace(batch_id: UUID, trace_id: str, db: Session = Depends(get_db)) -> dict:
    batch_or_404(db, batch_id)
    run = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.trace_id == trace_id))
    if run is None:
        raise HTTPException(404, detail={"code": "TRACE_NOT_FOUND", "message": "Trace 不存在"})
    events = db.scalars(select(TraceEvent).where(TraceEvent.batch_id == batch_id, TraceEvent.run_id == run.id).order_by(TraceEvent.sequence_no)).all()
    return {
        "trace_id": run.trace_id,
        "run_id": run.id,
        "thread_id": f"{batch_id}:{run.conversation_id}:{run.message_id}",
        "state": run.state,
        "events": [{
            "sequence_no": event.sequence_no,
            "node": event.node,
            "status": event.status,
            "input": event.input_summary,
            "output": event.output_summary,
            "duration_ms": event.duration_ms,
            "error_code": event.error_code,
            "created_at": event.created_at,
        } for event in events],
    }
