from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import AiRun, Message, TraceEvent, KnowledgeCitation, KnowledgeVersion, MessageKnowledgeRef
from app.db.session import get_db
from app.services.agent_workflow import run_message
from app.dependencies.auth import Actor, require
from app.services.authorization import conversation_for, visible_run, trace_summary
from app.services.citations import describe, source_entities
from app.services.knowledge_search import search
from app.schemas import AttachCitation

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


@router.get("/batches/{batch_id}/runs/{run_id}/knowledge-citations", summary="查看本轮知识依据及实际采用情况")
def run_citations(batch_id: UUID, run_id: str, actor: Actor = Depends(require("trace:read")),
                  db: Session = Depends(get_db)) -> dict:
    run = db.get(AiRun, (batch_id, run_id))
    if run is None:
        raise HTTPException(404, {"code": "AI_RUN_NOT_FOUND", "message": "AI 运行记录不存在"})
    conversation_for(db, actor, run.conversation_id)
    stmt = select(KnowledgeCitation, KnowledgeVersion, MessageKnowledgeRef).join_from(
        KnowledgeCitation, KnowledgeVersion,
    ).join_from(
        KnowledgeCitation, MessageKnowledgeRef,
        (MessageKnowledgeRef.batch_id == KnowledgeCitation.batch_id)
        & (MessageKnowledgeRef.citation_id == KnowledgeCitation.id), isouter=True,
    ).where(
        KnowledgeCitation.batch_id == batch_id, KnowledgeCitation.run_id == run_id,
    ).order_by(KnowledgeCitation.purpose, KnowledgeCitation.rank)
    if "knowledge:internal" not in actor.grants:
        stmt = stmt.where(KnowledgeCitation.purpose == "customer")
    return {"run_id": run_id, "message_id": run.message_id,
            "items": [{**describe(c, v, actor.batch.clock_now),
                       "outbound_message_id": link.outbound_message_id if link else None}
                      for c, v, link in db.execute(stmt)]}


@router.post("/batches/{batch_id}/messages/{message_id}/knowledge-citations", summary="为本轮人工回复选用公开知识")
def attach_citation(batch_id: UUID, message_id: str, body: AttachCitation,
                    actor: Actor = Depends(require("message:send")), db: Session = Depends(get_db)) -> dict:
    message = db.get(Message, (batch_id, message_id))
    if not message or message.direction != "inbound":
        raise HTTPException(404, {"code": "SOURCE_MESSAGE_NOT_FOUND", "message": "客户消息不可用"})
    conversation = conversation_for(db, actor, message.conversation_id, lock=True)
    if conversation.status == "closed" or conversation.current_message_version != body.conversation_version:
        raise HTTPException(409, {"code": "STALE_CONVERSATION", "message": "请刷新会话"})
    entities = source_entities(db, message)
    result = search(db, actor.batch, body.query.strip(), entities.get("product_id"),
                    get_settings(), scope="public", color_code=entities.get("color_code"))
    hit = next((h for h in result.hits if h.ref == body.reference), None)
    if result.error or hit is None:
        raise HTTPException(409, {"code": "EVIDENCE_STALE", "message": "该片段已失效或不适用，请重新搜索"})
    c = db.scalar(select(KnowledgeCitation).where(
        KnowledgeCitation.batch_id == batch_id, KnowledgeCitation.source_message_id == message_id,
        KnowledgeCitation.reference == hit.ref, KnowledgeCitation.run_id.is_(None),
        KnowledgeCitation.purpose == "customer",
    ))
    if c is None:
        c = KnowledgeCitation(
            batch_id=batch_id, id=str(uuid4()), source_message_id=message_id,
            version_id=hit.version.id, chunk_id=hit.chunk.id if hit.chunk else None,
            purpose="customer", reference=hit.ref, prompt_included=False, draft_used=False,
            quote_snapshot={**hit.metadata(result.hits.index(hit) + 1), "body": hit.text,
                            "product_id": hit.version.product_id},
        )
        db.add(c)
        db.flush()
    data = describe(c, hit.version, actor.batch.clock_now)
    db.commit()
    return data
