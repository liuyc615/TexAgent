import time as timer
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Header
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timezone import SHANGHAI
from app.core.config import get_settings
from app.services.model_library import resolve_models
from app.db.models import DemoBatch, AuditLog, Conversation, AiRun, Message, TraceEvent, KnowledgeCitation, KnowledgeVersion, MessageKnowledgeRef
from app.db.session import get_db
from app.services.agent_workflow import build_workflow, policy_block, run_message
from app.services.deepseek import PROMPT_VERSION, understand
from app.services import model_budget
from app.services.knowledge_reranker import RerankError, configured, model_directory, rerank
from app.services.ai_options import effective_options, merge_options, model_settings
from app.dependencies.auth import Actor, require
from app.services.authorization import conversation_filter, conversation_for, visible_run, trace_summary
from app.services.citations import describe, source_entities
from app.services.knowledge_search import search
from app.schemas import ConnectionTestRequest, LivePreviewRequest, AIPreviewRequest, AttachCitation, CitationFeedback

router = APIRouter(tags=["AI workflow and traces"])


def ai_config(settings=None) -> dict:
    settings = settings or get_settings()
    has_key = bool(settings.deepseek_api_key.get_secret_value().strip())
    return {
        "ai_mode": settings.ai_mode,
        "prompt_version": PROMPT_VERSION if settings.ai_mode == "live" else "mock-rules-v1",
        "knowledge_min_lexical_score": settings.knowledge_min_lexical_score,
        "knowledge_top_k": settings.knowledge_top_k,
        "provider": settings.chat_provider if settings.ai_mode == "live" else "mock",
        "model": settings.deepseek_model if settings.ai_mode == "live" else None,
        "has_api_key": has_key,
        "configured": settings.ai_mode == "live" and has_key,
        "connectivity_verified": False,
        "understanding_enabled": settings.deepseek_enable_understanding,
        "timeout_seconds": settings.deepseek_timeout_seconds,
        "message_budget_cny": (str(settings.deepseek_message_budget_cny) if settings.deepseek_message_budget_cny is not None else None),
        "rolling_budget_cny": (str(settings.deepseek_rolling_budget_cny) if settings.deepseek_rolling_budget_cny is not None else None),
        "rolling_budget_days": 30,
        "budget_configured": settings.deepseek_message_budget_cny is not None
                             and settings.deepseek_rolling_budget_cny is not None
                             and settings.deepseek_input_cny_per_million is not None
                             and settings.deepseek_output_cny_per_million is not None,
        "generated_replies_require_review": True,
        "business_data_source": "synthetic",
        "billing_currency": "CNY",
        "pricing_configured": settings.deepseek_input_cny_per_million is not None and settings.deepseek_output_cny_per_million is not None,
    }


@router.post("/ai/reranker-test", summary="测试本地重排序模型")
def probe_reranker(actor: Actor = Depends(require("config:write")), db: Session = Depends(get_db)):
    return test_rank(resolve_models(db, actor.batch.id, get_settings()))


def test_rank(settings):
    from time import monotonic

    if not configured(settings):
        raise HTTPException(409, {"code": "RERANK_UNAVAILABLE", "message": "请先配置本地重排序模型"})
    start = monotonic()
    try:
        result = rerank("这款布的克重是多少？", {"spec": "面料克重为每平方米 220 克。", "other": "交期需要复核。"},
                        settings.model_copy(update={"reranker_timeout_ms": 30000}))
    except RerankError as exc:
        raise HTTPException(503, {"code": str(exc), "message": "本地重排序测试未完成：" + str(exc)}) from exc
    return {"elapsed_ms": round((monotonic() - start) * 1000), "matched": result.scores["spec"] > result.scores["other"]}


@router.get("/ai/config", summary="查询模型状态和当前批次策略")
def current_config(actor: Actor = Depends(require("config:read")), db: Session = Depends(get_db)) -> dict:
    settings = resolve_models(db, actor.batch.id, get_settings())
    batch = actor.batch
    pending = db.scalar(select(func.count()).select_from(AiRun).where(
        AiRun.batch_id == batch.id, AiRun.state == "waiting_review", AiRun.reply_draft.is_not(None),
    ))
    options = effective_options(batch, settings)
    return {
        **ai_config(settings), **model_budget.snapshot(settings.deepseek_rolling_budget_cny),
        **{k: options[k] for k in ("knowledge_top_k", "knowledge_min_lexical_score",
                                    "understanding_enabled", "planning_enabled", "timeout_seconds")},
        "embedding_mode": settings.embedding_mode, "reranker_mode": settings.reranker_mode,
        "embedding_model": settings.embedding_model, "rerank_available": configured(settings),
        "reranker_model": model_directory(settings.reranker_model_path).name if configured(settings) else None,
        "options": options, "policy_version": batch.policy["version"],
        "history": batch.configuration.get("ai_revisions", []), "pending_drafts": pending,
    }


@contextmanager
def _paid_test(actor: Actor, db: Session, kind: str, settings=None):
    settings = settings or resolve_models(db, actor.batch.id, get_settings())
    config = ai_config(settings)
    if not config["configured"] or not config["budget_configured"]:
        raise HTTPException(409, {"code": "MODEL_NOT_READY", "message": "请先配置云端模式、密钥、单价和两项预算"})
    test_id = f"TEST-{uuid4().hex}"
    reserved, error = model_budget.reserve(
        test_id, settings.deepseek_message_budget_cny, settings.deepseek_rolling_budget_cny,
    )
    if error:
        raise HTTPException(409, {"code": error, "message": "模型预算不足或暂不可用"})
    # Leave the conservative reservation intact on unexpected interruptions.
    calls = []
    yield reserved, calls
    model_budget.finalize(test_id, calls)
    db.add(AuditLog(batch_id=actor.batch.id, action_id=test_id, actor_id=actor.user.id,
                    actor_role=actor.user.role, action_type=kind, resource_type="ai_test",
                    resource_id=test_id, result="failed" if any(c["error_code"] for c in calls) else "succeeded",
                    details={"calls": calls, "policy_version": actor.batch.policy["version"]}))
    db.commit()


@router.post("/ai/connection-test", summary="用固定文本验证模型连接，计入全局预算")
def connection_test(body: ConnectionTestRequest, actor: Actor = Depends(require("config:write")),
                    db: Session = Depends(get_db)) -> dict:
    settings = model_settings(resolve_models(db, actor.batch.id, get_settings()), actor.batch.policy)
    return test_chat(actor, db, settings)


def test_chat(actor, db, settings):
    with _paid_test(actor, db, "model_connection", settings) as (reserved, calls):
        call = understand("你好", {}, deadline=timer.perf_counter() + settings.deepseek_timeout_seconds,
                          budget_remaining=reserved, settings=settings, retry=False)
        calls.extend(call.attempts())
    return {"verified": call.status == "succeeded", "calls": calls}


@router.post("/ai/preview", summary="只读规则预览，不调用模型")
def ai_preview(body: AIPreviewRequest, actor: Actor = Depends(require("config:write")),
               db: Session = Depends(get_db)) -> dict:
    return _preview(body, actor, db)


@router.post("/ai/live-preview", summary="按候选策略调试，模型调用计入全局预算")
def live_preview(body: LivePreviewRequest, actor: Actor = Depends(require("config:write")),
                 db: Session = Depends(get_db)) -> dict:
    return _preview(body, actor, db, live=True)


def _preview(body: AIPreviewRequest, actor: Actor, db: Session, live: bool = False) -> dict:
    current = actor.batch
    if body.expected_version is not None and current.policy["version"] != body.expected_version:
        raise HTTPException(409, {"code": "POLICY_CHANGED", "message": "策略已更新，请重新加载后再预览"})
    overrides = body.options.model_dump(exclude_none=True) if body.options else {}
    _, config = merge_options(current, overrides)
    # A transient copy prevents unsaved options from being flushed into the real batch.
    batch = DemoBatch(id=current.id, initial_time=current.initial_time, configuration=config)
    message = Message(batch_id=batch.id, id="preview", conversation_id="preview",
                      channel="preview", channel_account="preview", direction="inbound",
                      status="received", content=body.message)
    conversation = Conversation(batch_id=batch.id, id="preview", customer_id=None,
                                contact_id=None, channel="preview", channel_account="preview",
                                owner_mode="ai", status="new", pending_context={})
    state = {
        "batch": batch, "message": message, "conversation": conversation,
        "intent": "other", "additional_intents": [], "entities": {}, "route": "review",
        "risk_level": "medium", "required_queries": [], "evidence_refs": [],
        "staff_evidence_refs": [], "evidence": [], "trace_events": [], "llm_calls": [],
    }
    started = timer.perf_counter()
    if live:
        with _paid_test(actor, db, "model_preview") as (reserved, calls):
            state["live_budget_remaining"] = reserved
            result = build_workflow(db).invoke(state)
            calls.extend(result.get("llm_calls", []))
    else:
        result = build_workflow(db, force_mock=True).invoke(state)
    policy = batch.policy or {}
    policy_reason = policy_block(result["route"], result["intent"], policy, policy.get("version"))
    if policy_reason:
        result["route"] = "review"
        result["risk_level"] = "medium"
    evidence = [
        {key: item[key] for key in ("kind", "status", "reference", "title", "source", "rank") if key in item}
        for item in result.get("evidence", [])
        if item.get("visibility") != "internal" and item.get("kind") != "order"
    ]
    return {
        "preview": True, "mode": "live" if live else "mock", "persisted": False,
        "duration_ms": round((timer.perf_counter() - started) * 1000),
        "calls": result.get("llm_calls", []),
        "steps": [{"node": e["node"], "duration_ms": e["duration_ms"], "status": e["status"],
                   "reason": e["output_summary"].get("reason_code") or e.get("error_code")}
                  for e in result["trace_events"]],
        "intent": result["intent"], "additional_intents": result.get("additional_intents", []),
        "entities": result.get("entities", {}), "route": result["route"],
        "risk_level": result.get("risk_level"), "reply_draft": result.get("reply_draft"),
        "policy_version": policy["version"], "policy_reason": policy_reason, "evidence": evidence,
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


@router.get("/batches/{batch_id}/traces", summary="按会话和状态查询 Trace 列表")
def list_traces(batch_id: UUID, conversation_id: str | None = None, status: str | None = None,
                page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                actor: Actor = Depends(require("trace:read")), db: Session = Depends(get_db)) -> dict:
    if status and status not in {"running", "waiting_review", "succeeded", "failed", "invalidated"}:
        raise HTTPException(422, {"code": "INVALID_TRACE_STATUS", "message": "Trace 状态无效"})
    stmt = select(AiRun).join(
        Conversation, (Conversation.batch_id == AiRun.batch_id)
        & (Conversation.id == AiRun.conversation_id),
    ).where(AiRun.batch_id == batch_id, conversation_filter(actor))
    if conversation_id:
        stmt = stmt.where(AiRun.conversation_id == conversation_id)
    if status:
        stmt = stmt.where(AiRun.state == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    runs = db.scalars(stmt.order_by(AiRun.created_at.desc(), AiRun.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    run_ids = [run.id for run in runs]
    events_by_run = {run_id: [] for run_id in run_ids}
    if run_ids:
        for event in db.scalars(select(TraceEvent).where(
                TraceEvent.batch_id == batch_id, TraceEvent.run_id.in_(run_ids),
            ).order_by(TraceEvent.run_id, TraceEvent.sequence_no)):
            events_by_run[event.run_id].append({
                "sequence_no": event.sequence_no, "node": event.node, "status": event.status,
                "duration_ms": event.duration_ms, "error_code": event.error_code,
            })
    return {"page": page, "page_size": page_size, "total": total, "items": [
        {"trace_id": run.trace_id, "run_id": run.id,
         "thread_id": f"{batch_id}:{run.conversation_id}:{run.message_id}",
         "message_id": run.message_id, "state": run.state, "route": run.route,
         "duration_ms": run.duration_ms, "model_call_count": sum(
             1 for call in (run.model_metadata or {}).get("calls", []) if call.get("attempted")),
         "events": events_by_run[run.id]}
        for run in runs
    ]}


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
    if (conversation.status == "closed" or conversation.current_message_version != body.conversation_version
            or (message.ingested_at and message.inbound_seq != conversation.current_message_version)):
        raise HTTPException(409, {"code": "STALE_CONVERSATION", "message": "请刷新会话"})
    entities = source_entities(db, message)
    result = search(db, actor.batch, body.query.strip(), entities.get("product_id"),
                    model_settings(resolve_models(db, actor.batch.id, get_settings()), actor.batch.policy), scope="public", color_code=entities.get("color_code"))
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


@router.get("/batches/{batch_id}/knowledge/documents/{document_id}/references", summary="按文档反查成功发送的引用")
def references(batch_id: UUID, document_id: str, version: int | None = Query(None, ge=1),
               start: date | None = Query(None, alias="from"), end: date | None = Query(None, alias="to"),
               page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
               actor: Actor = Depends(require("conversation:read")), db: Session = Depends(get_db)) -> dict:
    if start and end and start > end:
        raise HTTPException(422, {"code": "INVALID_DATE_RANGE", "message": "结束日期须不早于开始日期"})
    stmt = (select(Message, KnowledgeCitation, MessageKnowledgeRef.confirmed_by)
            .join_from(Message, Conversation).join_from(Message, MessageKnowledgeRef)
            .join_from(MessageKnowledgeRef, KnowledgeCitation).join_from(KnowledgeCitation, KnowledgeVersion)
            .where(Message.batch_id == batch_id, conversation_filter(actor), Message.status == "sent",
                   Message.direction == "outbound", KnowledgeVersion.document_id == document_id,
                   KnowledgeCitation.purpose == "customer"))
    if version:
        stmt = stmt.where(KnowledgeVersion.version == version)
    if start:
        stmt = stmt.where(Message.created_at >= datetime.combine(start, time.min, SHANGHAI))
    if end:
        stmt = stmt.where(Message.created_at < datetime.combine(end + timedelta(days=1), time.min, SHANGHAI))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.execute(stmt.order_by(Message.created_at.desc(), Message.id, KnowledgeCitation.id)
                      .offset((page - 1) * page_size).limit(page_size))
    return {"page": page, "page_size": page_size, "total": total, "items": [
        {"conversation_id": m.conversation_id, "message_id": m.id, "sent_at": m.created_at,
         "content": m.content, "confirmed_by": user, "citation_id": c.id,
         "reference": c.reference, "quote": c.quote_snapshot} for m, c, user in rows
    ]}


@router.post("/batches/{batch_id}/knowledge/citations/{citation_id}:feedback", status_code=201,
             summary="记录引用反馈")
def citation_feedback(batch_id: UUID, citation_id: str, body: CitationFeedback,
                      key: str = Header(alias="Idempotency-Key"),
                      actor: Actor = Depends(require("conversation:read")), db: Session = Depends(get_db)) -> dict:
    from app.api.human import _action, _operation
    from app.db.models import IdempotencyRecord
    if body.action_id != key:
        raise HTTPException(422, {"code": "INVALID_ACTION", "message": "确认操作编号不一致"})
    citation = db.get(KnowledgeCitation, (batch_id, citation_id))
    if not citation or (citation.purpose == "staff" and "knowledge:internal" not in actor.grants):
        raise HTTPException(404, {"code": "NOT_FOUND", "message": "引用不可用"})
    source = db.get(Message, (batch_id, citation.source_message_id))
    conversation_for(db, actor, source.conversation_id, lock=True)
    action = "knowledge_feedback"
    prior = _action(actor, db, action, key, {"citation_id": citation_id, **body.model_dump()})
    if prior:
        return {"audit_id": prior.resource_id, "duplicate": True}
    audit = AuditLog(batch_id=batch_id, action_id=key, actor_id=actor.user.id, actor_role=actor.user.role,
                     action_type=action, resource_type="knowledge_citation", resource_id=citation_id,
                     result="succeeded", details={"rating": body.rating, "note": body.note,
                                                  "version_id": citation.version_id})
    db.add(audit)
    db.flush()
    record = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == _operation(actor, action), IdempotencyRecord.key == key))
    record.resource_id = str(audit.id)
    db.commit()
    return {"audit_id": str(audit.id), "duplicate": False}
