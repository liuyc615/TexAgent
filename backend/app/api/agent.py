from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import AiRun, Message, TraceEvent
from app.db.session import get_db
from app.services.agent_workflow import run_message
from app.dependencies.auth import Actor, require
from app.services.authorization import conversation_for, visible_run, trace_summary

router = APIRouter(tags=["AI workflow and traces"])


@router.get("/ai/config", dependencies=[Depends(require("config:read"))], summary="查询脱敏的模型配置状态，不触发付费调用")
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
        "billing_currency": "CNY",
        "pricing_configured": settings.deepseek_input_cny_per_million is not None and settings.deepseek_output_cny_per_million is not None,
    }


@router.post("/batches/{batch_id}/messages/{message_id}/runs", summary="按配置执行 LangGraph 工作流")
def execute_run(batch_id: UUID, message_id: str, actor: Actor = Depends(require("run:execute")), db: Session = Depends(get_db)) -> dict:
    batch = actor.batch
    message = db.get(Message, (batch_id, message_id))
    if message is None or message.direction != "inbound":
        raise HTTPException(404, detail={"code": "INBOUND_MESSAGE_NOT_FOUND", "message": "入站消息不存在"})
    conversation = conversation_for(db, actor, message.conversation_id, lock=True)
    if conversation.owner_mode == "human":
        raise HTTPException(409, detail={"code": "AI_DISABLED", "message": "当前会话已关闭 AI 辅助，只能由客服处理"})
    if conversation.owner_mode == "pending_takeover":
        raise HTTPException(409, detail={"code": "WAITING_HUMAN_DECISION", "message": "当前会话等待客服决定是否接管"})
    existing = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.message_id == message_id))
    run = run_message(db, batch, message, conversation)
    return {**visible_run(actor, run), "duplicate": existing is not None}


@router.get("/batches/{batch_id}/runs/{run_id}", summary="查询 AI 运行结果")
def get_run(batch_id: UUID, run_id: str, actor: Actor = Depends(require("trace:read")), db: Session = Depends(get_db)) -> dict:
    run = db.get(AiRun, (batch_id, run_id))
    if run is None:
        raise HTTPException(404, detail={"code": "AI_RUN_NOT_FOUND", "message": "AI 运行记录不存在"})
    conversation_for(db, actor, run.conversation_id)
    return visible_run(actor, run)


def _visible_event(actor: Actor, event: TraceEvent) -> dict:
    output = dict(event.output_summary)
    micros = output.pop("_duration_us", None)
    # Historical simulated sends used a constant zero without measuring a write.
    unmeasured = event.node == "mock_send" and event.duration_ms == 0 and micros is None
    return {
        "sequence_no": event.sequence_no, "node": event.node, "status": event.status,
        "input": trace_summary(actor, event.input_summary), "output": trace_summary(actor, output),
        "duration_ms": None if unmeasured else event.duration_ms, "duration_us": micros,
        "error_code": event.error_code, "created_at": event.created_at,
    }


@router.get("/batches/{batch_id}/traces/{trace_id}", summary="按节点顺序查询 Trace")
def get_trace(batch_id: UUID, trace_id: str, actor: Actor = Depends(require("trace:read")), db: Session = Depends(get_db)) -> dict:
    run = db.scalar(select(AiRun).where(AiRun.batch_id == batch_id, AiRun.trace_id == trace_id))
    if run is None:
        raise HTTPException(404, detail={"code": "TRACE_NOT_FOUND", "message": "Trace 不存在"})
    conversation_for(db, actor, run.conversation_id)
    events = db.scalars(select(TraceEvent).where(TraceEvent.batch_id == batch_id, TraceEvent.run_id == run.id).order_by(TraceEvent.sequence_no)).all()
    return {
        "trace_id": run.trace_id,
        "run_id": run.id,
        "thread_id": f"{batch_id}:{run.conversation_id}:{run.message_id}",
        "message_id": run.message_id,
        "state": run.state,
        "route": run.route,
        "duration_ms": run.duration_ms,
        "model_call_count": sum(1 for call in (run.model_metadata or {}).get("calls", []) if call.get("attempted")),
        "events": [_visible_event(actor, event) for event in events],
    }
