import re
import time
from datetime import datetime, timedelta
from typing import NotRequired, TypedDict
from uuid import uuid4
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import (
    AiRun,
    Conversation,
    CustomerOrder,
    DemoBatch,
    InventorySnapshot,
    KnowledgeDocument,
    KnowledgeVersion,
    Message,
    TraceEvent,
)
from app.services.deepseek import compose as deepseek_compose
from app.services.deepseek import understand as deepseek_understand
from app.services.deepseek import IntentPrediction, PROMPT_VERSION, ReplyPrediction, summarize_calls
from app.services.embeddings import encode_texts


class WorkflowState(TypedDict):
    batch: DemoBatch
    message: Message
    conversation: Conversation
    intent: str
    entities: dict[str, str]
    route: str
    risk_level: str
    required_queries: list[str]
    evidence_refs: list[str]
    evidence: list[dict[str, object]]
    trace_events: list[dict[str, object]]
    reply_draft: NotRequired[str | None]
    llm_calls: NotRequired[list[dict[str, object]]]


STOCK_TERMS = ("库存", "现货", "可用量", "还有多少", "还有货", "还有吗", "有货吗", "有货没有", "有多少", "几米", "有没有货", "余量", "剩多少", "可供数量", "inventory", "in stock", "available stock")
QUALITY_TERMS = ("质量", "色差", "色偏", "瑕疵", "投诉", "退货", "赔偿", "索赔", "破洞", "污渍", "缩水", "染错", "样卡", "留样", "不一样", "偏紫")
ORDER_TERMS = ("订单", "订单号", "那一单", "这一单", "发货", "出库", "打样", "投产", "交期", "什么时候到", "何时到", "生产进度", "生产情况", "进度")
DELIVERY_TERMS = ("预计日期", "哪天能交", "交付", "到货", "送到", "承诺", "保证", "确保", "之前送")
CERT_TERMS = ("认证", "证书", "检测报告", "检测项目", "欧盟", "出口")
AFTER_SALES_TERMS = ("售后", "退全款", "换掉", "赔我", "售后工单")
HANDOFF_TERMS = ("转人工", "真人", "人工处理", "不要机器人", "非常不满意", "别再给我发")
SPEC_TERMS = ("成分", "门幅", "幅宽", "克重", "每平方米", "比例", "各占", "规格", "参数", "材质", "面料")
PRODUCT_ALIASES = {
    "纯棉精梳汗布": "JX-220",
    "棉氨弹力汗布": "JX-180",
    "涤棉斜纹布": "JX-310",
    "速干网眼布": "JX-145",
    "棉麻平纹布": "JX-260",
    "双面摇粒绒": "JX-400",
}


def _entities(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    product = re.search(r"(?<![A-Za-z0-9-])JX-\d{3}(?![A-Za-z0-9-])", text, re.IGNORECASE)
    color = re.search(r"(?<![A-Za-z0-9-])\d{2}-\d{4}(?![A-Za-z0-9-])", text)
    order = re.search(r"(?<![A-Za-z0-9-])TX-\d{8}-\d{3}(?![A-Za-z0-9-])", text, re.IGNORECASE)
    if product:
        found["product_id"] = product.group(0).upper()
    else:
        for alias, product_id in PRODUCT_ALIASES.items():
            if alias in text:
                found["product_id"] = product_id
                break
    if color:
        found["color_code"] = color.group(0)
    if order:
        found["order_id"] = order.group(0).upper()
    return found


def _search_terms(text: str) -> list[str]:
    terms: list[str] = []
    for token in re.findall(r"[a-z0-9][a-z0-9-]*|[\u4e00-\u9fff]+", text.casefold()):
        if re.fullmatch(r"[\u4e00-\u9fff]+", token):
            terms.extend(token[index : index + 2] for index in range(max(1, len(token) - 1)))
        else:
            terms.append(token)
    return terms


def _reply_validation_error(prediction: ReplyPrediction, state: WorkflowState, fallback: str) -> str | None:
    if not set(prediction.evidence_refs).issubset(state["evidence_refs"]):
        return "UNKNOWN_EVIDENCE_REFERENCE"
    if state["evidence_refs"] and not prediction.evidence_refs:
        return "EVIDENCE_REFERENCE_REQUIRED"
    if any(term in prediction.body for term in (
        "已发送", "已创建", "已建单", "已退款", "已分派", "已下单", "保证", "确保", "一定能", "包赔", "承诺",
    )):
        return "UNSUPPORTED_ACTION_OR_PROMISE"
    if state["intent"] in {"quality", "cert", "after_sales", "order", "delivery", "other"} and not any(
        word in prediction.body for word in ("核实", "复核", "人工确认", "人工处理", "客服确认")
    ):
        return "HUMAN_REVIEW_NOTICE_REQUIRED"
    # Numeric checks reduce accidental hallucination, they are not a proof of
    # factual correctness. Cloud drafts still require human confirmation in V1.
    source = fallback + " ".join(str(item) for item in state["evidence"] if item.get("status") == "ok")
    allowed_numbers = set(re.findall(r"\d+(?:\.\d+)?", source))
    if not set(re.findall(r"\d+(?:\.\d+)?", prediction.body)).issubset(allowed_numbers):
        return "UNSUPPORTED_NUMERIC_CLAIM"
    return None


def _append_trace(state: WorkflowState, node: str, started: float, input_summary: dict, output_summary: dict, *, status: str = "succeeded", error_code: str | None = None) -> list[dict[str, object]]:
    events = list(state.get("trace_events", []))
    events.append({
        "sequence_no": len(events) + 1,
        "node": node,
        "status": status,
        "error_code": error_code,
        "input_summary": input_summary,
        "output_summary": output_summary,
        "duration_ms": max(0, round((time.perf_counter() - started) * 1000)),
    })
    return events


def build_workflow(db: Session):
    def understand(state: WorkflowState) -> dict:
        started = time.perf_counter()
        text = state["message"].content
        lowered = text.casefold()
        entities = _entities(text)
        if state["conversation"].owner_mode in {"human", "pending_takeover"}:
            return {"intent": "other", "entities": {}, "trace_events": _append_trace(
                state, "understand", started, {"message_id": state["message"].id},
                {"model_skipped": "human_owned", "owner_mode": state["conversation"].owner_mode},
            )}
        if any(term in lowered for term in HANDOFF_TERMS):
            intent = "other"
        elif any(term in lowered for term in QUALITY_TERMS):
            intent = "quality"
        elif any(term in lowered for term in AFTER_SALES_TERMS):
            intent = "after_sales"
        elif any(term in lowered for term in CERT_TERMS):
            intent = "cert"
        elif any(term in lowered for term in DELIVERY_TERMS) and any(term in lowered for term in STOCK_TERMS):
            intent = "delivery"
        elif any(term in lowered for term in STOCK_TERMS):
            intent = "stock"
        elif any(term in lowered for term in DELIVERY_TERMS):
            intent = "delivery"
        elif any(term in lowered for term in ORDER_TERMS) or "order_id" in entities:
            intent = "order"
        elif any(term in lowered for term in SPEC_TERMS):
            intent = "spec"
        elif any(term in lowered for term in ("你好", "您好", "在吗", "hello", "hi")):
            intent = "greeting"
        else:
            intent = "other"
        calls = list(state.get("llm_calls", []))
        llm = None
        settings = get_settings()
        if settings.ai_mode == "live" and settings.deepseek_enable_understanding:
            llm = deepseek_understand(text, entities)
            if isinstance(llm.value, IntentPrediction):
                candidate = llm.value
                proposed = candidate.entities.model_dump(exclude_none=True)
                if candidate.confidence < 0.8:
                    llm.status, llm.error_code = "rejected", "LOW_CONFIDENCE"
                elif any(value != entities.get(key) for key, value in proposed.items()):
                    llm.status, llm.error_code = "rejected", "UNGROUNDED_ENTITY"
                elif candidate.intent == "stock" and not any(term in lowered for term in STOCK_TERMS):
                    llm.status, llm.error_code = "rejected", "STOCK_INTENT_REQUIRED"
                elif intent in {"quality", "after_sales", "cert", "delivery", "order", "stock"} or any(term in lowered for term in HANDOFF_TERMS):
                    # Rules retain priority over model attempts to downgrade risk.
                    if candidate.intent != intent:
                        llm.status, llm.error_code = "rejected", "RULE_POLICY_PRIORITY"
                else:
                    intent = candidate.intent
            calls.append(llm.metadata())
        return {
            "intent": intent,
            "entities": entities,
            "llm_calls": calls,
            "trace_events": _append_trace(state, "understand", started, {"message_id": state["message"].id}, {"intent": intent, "entities": entities, "model_call": llm.metadata() if llm else None}, status="degraded" if llm and llm.error_code else "succeeded", error_code=llm.error_code if llm else None),
        }

    def route(state: WorkflowState) -> dict:
        started = time.perf_counter()
        intent = state["intent"]
        entities = state["entities"]
        queries: list[str] = []
        route_name = "auto"
        risk = "low"
        if state["conversation"].owner_mode in {"human", "pending_takeover"}:
            route_name, risk = "handoff", "high"
        elif intent in {"quality", "cert", "after_sales"}:
            route_name, risk = "review", "high"
            queries = ["knowledge"]
            if intent == "quality" and entities.get("order_id"):
                queries = ["customer", "order", "knowledge"]
            elif intent == "cert" and entities.get("order_id"):
                queries = ["order", "knowledge"]
        elif intent == "delivery":
            route_name, risk = "review", "medium"
            if entities.get("order_id"):
                queries = ["order"]
            if any(term in state["message"].content.casefold() for term in STOCK_TERMS) and entities.get("product_id") and entities.get("color_code"):
                queries = ["stock"]
        elif intent == "stock":
            if not entities.get("product_id") or not entities.get("color_code"):
                route_name, risk = "clarify", "medium"
            else:
                queries = ["stock"]
        elif intent == "spec":
            if not entities.get("product_id"):
                route_name, risk = "clarify", "low"
            else:
                queries = ["knowledge"]
        elif intent == "order":
            route_name, risk = ("review", "medium") if entities.get("order_id") else ("clarify", "low")
            if entities.get("order_id"):
                queries = ["order"]
        elif intent == "other":
            route_name, risk = ("handoff", "high") if any(term in state["message"].content.casefold() for term in HANDOFF_TERMS) else ("review", "medium")
        return {
            "route": route_name,
            "risk_level": risk,
            "required_queries": queries,
            "trace_events": _append_trace(state, "route", started, {"intent": intent}, {"route": route_name, "queries": queries, "risk_level": risk}),
        }

    def query_business_data(state: WorkflowState) -> dict:
        started = time.perf_counter()
        batch = state["batch"]
        message = state["message"]
        entities = state["entities"]
        evidence: list[dict[str, object]] = []
        references: list[str] = []
        for query_name in state["required_queries"]:
            if query_name == "stock":
                row = db.scalar(select(InventorySnapshot).where(
                    InventorySnapshot.batch_id == batch.id,
                    InventorySnapshot.product_id == entities["product_id"],
                    InventorySnapshot.color_code == entities["color_code"],
                ).order_by(InventorySnapshot.updated_at.desc()).limit(1))
                max_age = int(batch.configuration.get("policy", {}).get("stock_max_age_minutes", 30))
                if row is None:
                    result: dict[str, object] = {"kind": "stock", "status": "not_found"}
                elif row.updated_at < batch.initial_time - timedelta(minutes=max_age):
                    result = {"kind": "stock", "status": "stale"}
                else:
                    updated_at = row.updated_at.astimezone(ZoneInfo(batch.timezone))
                    result = {"kind": "stock", "status": "ok", "available_quantity": str(row.available_quantity), "updated_at": updated_at.isoformat()}
                evidence.append(result)
                if result["status"] == "ok":
                    references.append(f"inventory:{entities['product_id']}:{entities['color_code']}:{row.updated_at.isoformat()}")
            elif query_name == "knowledge":
                stmt = select(KnowledgeVersion, KnowledgeDocument).join(
                    KnowledgeDocument,
                    (KnowledgeDocument.batch_id == KnowledgeVersion.batch_id)
                    & (KnowledgeDocument.id == KnowledgeVersion.document_id),
                ).where(
                    KnowledgeVersion.batch_id == batch.id,
                    KnowledgeVersion.status == "published",
                    KnowledgeVersion.visibility == "public",
                    KnowledgeVersion.valid_from <= batch.initial_time,
                    (KnowledgeVersion.valid_to.is_(None) | (KnowledgeVersion.valid_to >= batch.initial_time)),
                    (KnowledgeVersion.product_id.is_(None) | (KnowledgeVersion.product_id == entities.get("product_id"))),
                )
                text = message.content.casefold()
                terms = _search_terms(text)
                ranked = []
                query_vector = encode_texts([message.content])
                search_mode = "mock_keyword"
                if query_vector:
                    distance = KnowledgeVersion.embedding.cosine_distance(query_vector[0])
                    vector_stmt = stmt.where(KnowledgeVersion.embedding.is_not(None)).order_by(
                        distance
                    ).limit(5)
                    vector_stmt = vector_stmt.add_columns(distance.label("distance"))
                    for version, document, distance_value in db.execute(vector_stmt).all():
                        score = max(0.0, 1.0 - float(distance_value))
                        ranked.append((score, version, document))
                    search_mode = "local_bge"
                else:
                    for version, document in db.execute(stmt).all():
                        haystack = f"{document.title} {version.body}".casefold()
                        score = sum(1 for term in terms if term in haystack) / max(1, len(terms))
                        if score:
                            ranked.append((score, version, document))
                ranked.sort(key=lambda item: (item[0], item[1].version), reverse=True)
                if ranked:
                    score, version, document = ranked[0]
                    evidence.append({"kind": "knowledge", "status": "ok", "document_id": document.id, "version": version.version, "title": document.title, "body": version.body, "score": score, "search_mode": search_mode})
                    references.append(f"{document.id}@{version.version}")
                else:
                    evidence.append({"kind": "knowledge", "status": "not_found", "search_mode": search_mode})
            elif query_name == "order":
                conversation = state["conversation"]
                order = db.scalar(select(CustomerOrder).where(
                    CustomerOrder.batch_id == batch.id,
                    CustomerOrder.id == entities["order_id"],
                    CustomerOrder.customer_id == conversation.customer_id,
                )) if conversation.customer_id else None
                if order:
                    evidence.append({"kind": "order", "status": "ok", "order_id": order.id, "stage": order.stage, "estimated_date": order.estimated_date.isoformat() if order.estimated_date else None})
                    references.append(f"order:{order.id}")
                else:
                    evidence.append({"kind": "order", "status": "not_found"})
        return {
            "evidence": evidence,
            "evidence_refs": references,
            "trace_events": _append_trace(state, "query", started, {"queries": state["required_queries"]}, {"results": [{key: value for key, value in item.items() if key != "body"} for item in evidence]}),
        }

    def risk_check(state: WorkflowState) -> dict:
        started = time.perf_counter()
        risk = state["risk_level"]
        route_name = state["route"]
        for result in state["evidence"]:
            if state["intent"] in {"stock", "spec"} and result.get("status") in {"not_found", "stale"}:
                route_name, risk = "clarify", "medium"
        return {
            "route": route_name,
            "risk_level": risk,
            "trace_events": _append_trace(state, "risk_check", started, {"evidence_count": len(state["evidence"])}, {"route": route_name, "risk_level": risk}),
        }

    def compose(state: WorkflowState) -> dict:
        started = time.perf_counter()
        route_name = state["route"]
        reply: str
        if state["conversation"].owner_mode in {"human", "pending_takeover"}:
            return {"route": "handoff", "reply_draft": None, "trace_events": _append_trace(
                state, "compose", started, {"route": route_name},
                {"draft_created": False, "model_skipped": "human_owned"},
            )}
        order_result = next((item for item in state["evidence"] if item["kind"] == "order" and item["status"] == "ok"), None)
        if route_name in {"review", "handoff", "human_only"}:
            if state["intent"] == "quality":
                reply = "请提供同一光源下的对比图和样布标签，必要时补充洗涤条件及测试前后尺寸，方便我们复核和核对。"
            elif state["intent"] == "cert":
                reply = "认证或检测资料需要重新核对认证范围、型号、目标市场、认证名称、订单号和检测项目，并核实报告后回复。"
            elif state["intent"] == "after_sales":
                reply = "售后申请请准备问题描述、样布标签和现场照片，我先请客服同事需人工核实并整理工单草稿。"
            if state["intent"] in {"order", "delivery"} and order_result:
                eta = f"，系统记录的预计日期为 {order_result['estimated_date']}" if order_result.get("estimated_date") else ""
                if state["intent"] == "delivery":
                    reply = f"交期未确认，系统记录的预计日期为 {order_result['estimated_date'] or '待确认'}，需生产计划复核后再确认。"
                else:
                    reply = f"系统记录显示订单当前进度为“{order_result['stage']}”{eta}。该信息仍需客服核实后确认。"
            elif state["intent"] == "delivery":
                reply = "交期未确认，交期和到货承诺需要客服及生产计划复核，需人工确认后再回复。"
            elif state["intent"] not in {"quality", "cert", "after_sales"}:
                reply = "我先为您转交客服同事核实，确认后再回复您。"
        elif route_name == "clarify":
            if state["intent"] == "stock":
                stock_result = next((item for item in state["evidence"] if item["kind"] == "stock"), None)
                if stock_result and stock_result.get("status") == "stale":
                    reply = "这条库存数据更新时间较早，库存待核实，我先请客服同事核实最新情况。"
                    route_name = "review"
                elif stock_result and stock_result.get("status") == "not_found":
                    reply = "暂时没有找到该面料型号和色号的库存记录，请确认查询信息。"
                else:
                    reply = "请补充面料型号（或面料名称）和色号，我再为您核对可用库存。"
            elif state["intent"] == "spec":
                reply = "请问您咨询的是哪款面料型号？"
            elif state["intent"] == "order":
                reply = "请补充订单号，我再为您核对订单进度。"
            else:
                reply = "为避免查错，请您补充具体的产品型号或色号。"
        elif state["intent"] == "stock":
            result = next(item for item in state["evidence"] if item["kind"] == "stock")
            quantity = float(result["available_quantity"])
            quantity_text = f"{quantity:g}"
            updated_at = result["updated_at"]
            try:
                updated_at = datetime.fromisoformat(str(updated_at)).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                pass
            if quantity == 0:
                reply = f"暂无可用库存，可用数量为 0 米，数据更新时间为 {updated_at}。"
            else:
                reply = f"当前可用库存为 {quantity_text} 米，数据更新时间为 {updated_at}。"
        elif state["intent"] == "spec":
            result = next((item for item in state["evidence"] if item["kind"] == "knowledge" and item["status"] == "ok"), None)
            reply = str(result["body"]) if result else "暂时没有找到可用的规格资料，我先请客服同事核实。"
            if result is None:
                route_name = "review"
        elif state["intent"] == "quality":
            reply = "请提供同一光源下的对比照片和样布标签，方便我们复核留样与质量情况。"
        elif state["intent"] == "cert":
            reply = "认证或检测资料需要人工核对型号、目标市场、认证名称和检测项目后再确认。"
        elif state["intent"] == "after_sales":
            reply = "售后申请请准备问题描述、样布标签和现场照片，我先请客服同事核实并整理工单草稿。"
        elif state["intent"] == "greeting":
            reply = "您好，很高兴为您服务。请问您想了解面料规格、库存还是订单进度？"
        else:
            reply = "我先请客服同事了解您的需求并协助处理。"
            route_name = "review"
        calls = list(state.get("llm_calls", []))
        llm = None
        settings = get_settings()
        if (
            settings.ai_mode == "live"
            and state["intent"] not in {"stock", "greeting"}
            and route_name not in {"clarify", "handoff", "human_only"}
        ):
            llm = deepseek_compose(
                text=state["message"].content, intent=state["intent"], route=route_name,
                evidence=state["evidence"], evidence_refs=state["evidence_refs"],
            )
            if isinstance(llm.value, ReplyPrediction):
                prediction = llm.value
                reason = _reply_validation_error(prediction, state, reply)
                if reason:
                    llm.status, llm.error_code = "rejected", reason
                else:
                    reply = prediction.body
            calls.append(llm.metadata())
            # V1 cloud-generated drafts require review. Existing deterministic
            # inventory, greeting and clarification paths keep their routes.
            route_name = "review"
        return {
            "route": route_name,
            "reply_draft": reply,
            "llm_calls": calls,
            "trace_events": _append_trace(
                state, "compose", started, {"route": route_name, "evidence_refs": state["evidence_refs"]},
                {"draft_created": True, "model_call": llm.metadata() if llm else None},
                status="degraded" if llm and llm.error_code else "succeeded", error_code=llm.error_code if llm else None,
            ),
        }

    def query_next(state: WorkflowState) -> str:
        return "query" if state["required_queries"] else "risk_check"

    graph = StateGraph(WorkflowState)
    graph.add_node("understand", understand)
    graph.add_node("route", route)
    graph.add_node("query", query_business_data)
    graph.add_node("risk_check", risk_check)
    graph.add_node("compose", compose)
    graph.add_edge(START, "understand")
    graph.add_edge("understand", "route")
    graph.add_conditional_edges("route", query_next, {"query": "query", "risk_check": "risk_check"})
    graph.add_edge("query", "risk_check")
    graph.add_edge("risk_check", "compose")
    graph.add_edge("compose", END)
    return graph.compile()


def run_message(db: Session, batch: DemoBatch, message: Message, conversation: Conversation) -> AiRun:
    existing = db.scalar(select(AiRun).where(AiRun.batch_id == batch.id, AiRun.message_id == message.id))
    if existing:
        return existing
    # Serialize runs for the same inbound message. The message is committed
    # before the workflow starts, so this row lock lets a concurrent callback
    # wait for the first run and then reuse it instead of creating a second run.
    locked_message = db.execute(
        select(Message)
        .where(Message.batch_id == batch.id, Message.id == message.id)
        .with_for_update()
    ).scalar_one_or_none()
    if locked_message is None:
        raise ValueError("入站消息不存在")
    existing = db.scalar(select(AiRun).where(AiRun.batch_id == batch.id, AiRun.message_id == message.id))
    if existing:
        return existing
    message = locked_message
    run_id = f"AR-{uuid4().hex[:16]}"
    trace_id = f"TR-{uuid4().hex[:16]}"
    started = time.perf_counter()
    state: WorkflowState = {
        "batch": batch,
        "message": message,
        "conversation": conversation,
        "intent": "other",
        "entities": {},
        "route": "review",
        "risk_level": "medium",
        "required_queries": [],
        "evidence_refs": [],
        "evidence": [],
        "trace_events": [],
        "llm_calls": [],
    }
    result = build_workflow(db).invoke(state)
    route_name = result["route"]
    needs_review = route_name in {"review", "handoff", "human_only"}
    usage_summary = summarize_calls(result.get("llm_calls", []))
    run = AiRun(
        batch_id=batch.id,
        id=run_id,
        trace_id=trace_id,
        conversation_id=conversation.id,
        message_id=message.id,
        intent=result["intent"],
        additional_intents=[],
        entities=result["entities"],
        route=route_name,
        risk_level=result["risk_level"],
        required_queries=result["required_queries"],
        evidence_refs=result["evidence_refs"],
        state="waiting_review" if needs_review else "succeeded",
        reply_draft=result.get("reply_draft"),
        prompt_version=PROMPT_VERSION if result.get("llm_calls") else "mock-rules-v1",
        model_mode=usage_summary["mode"],
        input_tokens=usage_summary["input_tokens"],
        output_tokens=usage_summary["output_tokens"],
        estimated_cost=usage_summary["estimated_cost"],
        model_metadata=usage_summary["metadata"],
        duration_ms=max(0, round((time.perf_counter() - started) * 1000)),
    )
    db.add(run)
    db.flush()
    for event in result["trace_events"]:
        db.add(TraceEvent(
            batch_id=batch.id,
            id=f"{run_id}-{event['sequence_no']:02d}",
            run_id=run_id,
            sequence_no=event["sequence_no"],
            node=event["node"],
            status=event["status"],
            input_summary=event["input_summary"],
            output_summary=event["output_summary"],
            duration_ms=event["duration_ms"],
            error_code=event.get("error_code"),
        ))
    if needs_review:
        conversation.status = "pending_agent"
        conversation.owner_mode = "pending_takeover"
    elif route_name in {"auto", "clarify"} and run.reply_draft:
        outbound_id = f"{run_id}-AI"
        db.add(Message(
            batch_id=batch.id, id=outbound_id, conversation_id=conversation.id,
            channel=conversation.channel, channel_account=conversation.channel_account,
            source_message_id=None, direction="outbound", status="sent",
            content=run.reply_draft, attachment_refs=[],
            created_at=message.created_at + timedelta(microseconds=1),
        ))
        db.add(TraceEvent(
            batch_id=batch.id, id=f"{run_id}-mock-send", run_id=run_id,
            sequence_no=len(result["trace_events"]) + 1, node="mock_send",
            status="succeeded", input_summary={"route": route_name},
            output_summary={"outbound_message_id": outbound_id, "channel_mode": "mock"},
            duration_ms=0,
        ))
        conversation.status = "waiting_customer"
    db.commit()
    db.refresh(run)
    return run


def run_response(run: AiRun) -> dict:
    return {
        "run_id": run.id,
        "trace_id": run.trace_id,
        "state": run.state,
        "intent": run.intent,
        "additional_intents": run.additional_intents,
        "entities": run.entities,
        "route": run.route,
        "risk_level": run.risk_level,
        "required_queries": run.required_queries,
        "evidence_refs": run.evidence_refs,
        "reply_draft": run.reply_draft,
        "model_mode": run.model_mode,
        "model_metadata": run.model_metadata,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "estimated_cost": run.estimated_cost,
        "duration_ms": run.duration_ms,
    }
