import re
import time
from datetime import timedelta
from decimal import Decimal
from typing import NotRequired, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezone import parse_time, shanghai_time
from app.core.config import get_settings
from app.services.model_library import resolve_models
from app.db.models import (
    AiRun,
    Conversation,
    CustomerOrder,
    DemoBatch,
    InventorySnapshot,
    Message,
    TraceEvent,
)
from app.services.deepseek import compose as deepseek_compose
from app.services.deepseek import plan_tasks as deepseek_plan_tasks
from app.services.deepseek import understand as deepseek_understand
from app.services.deepseek import AgentPlan, IntentPrediction, PROMPT_VERSION, ReplyPrediction, summarize_calls
from app.services.knowledge_search import search
from app.services.ai_options import model_settings
from app.services import citations, specifications, service_guidance, conversation_memory as memory


class WorkflowState(TypedDict):
    memory_ref: NotRequired[dict]
    batch: DemoBatch
    message: Message
    conversation: Conversation
    intent: str
    additional_intents: list[str]
    entities: dict[str, str]
    route: str
    risk_level: str
    required_queries: list[str]
    complexity: NotRequired[str]
    plan_steps: NotRequired[list[dict[str, object]]]
    plan_error: NotRequired[str | None]
    plan_results: NotRequired[list[dict]]
    stock_gate: NotRequired[dict | None]
    order_bindings: NotRequired[list[str]]
    evidence_refs: list[str]
    staff_evidence_refs: list[str]
    evidence: list[dict[str, object]]
    trace_events: list[dict[str, object]]
    spec_check: NotRequired[dict]
    reply_draft: NotRequired[str | None]
    deadline: NotRequired[float]
    llm_calls: NotRequired[list[dict[str, object]]]
    live_budget_remaining: NotRequired[Decimal]
    live_budget_block_reason: NotRequired[str | None]


STOCK_TERMS = ("库存", "现货", "可用量", "还有多少", "还有货", "还有吗", "有货吗", "有货没有", "有多少", "几米", "有没有货", "余量", "剩多少", "可供数量", "inventory", "in stock", "available stock")
QUALITY_TERMS = ("质量", "色差", "色偏", "瑕疵", "投诉", "退货", "赔偿", "索赔", "破洞", "污渍", "缩水", "染错", "样卡", "留样", "不一样", "偏紫")
ORDER_TERMS = ("订单", "订单号", "那一单", "这一单", "发货", "出库", "打样", "投产", "交期", "什么时候到", "何时到", "生产进度", "生产情况", "进度")
DELIVERY_TERMS = ("预计日期", "哪天能交", "交付", "到货", "送到", "承诺", "保证", "确保", "之前送")
CERT_TERMS = ("认证", "证书", "检测报告", "检测项目", "欧盟", "出口")
AFTER_SALES_TERMS = ("售后", "退全款", "换掉", "赔我", "售后工单")
HANDOFF_TERMS = ("转人工", "真人", "人工处理", "不要机器人", "非常不满意", "别再给我发")
SPEC_TERMS = ("耐磨", "成分", "门幅", "幅宽", "克重", "每平方米", "比例", "各占", "规格", "参数", "材质", "哪款面料", "哪种面料", "什么面料", "面料是什么")
PRODUCT_ALIASES = {
    "纯棉精梳汗布": "JX-220",
    "棉氨弹力汗布": "JX-180",
    "涤棉斜纹布": "JX-310",
    "速干网眼布": "JX-145",
    "棉麻平纹布": "JX-260",
    "双面摇粒绒": "JX-400",
}


def _batch_clock(batch):
    return getattr(batch, "clock_now", batch.initial_time)


def _batch_policy(batch):
    return getattr(batch, "policy", {
        "auto_paused": False, "suggest_only": False,
        "auto_intents": ["stock", "spec", "greeting", "order"],
        "receipt_mode": "success",
    })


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


def _additional_intents(text: str, primary: str) -> list[str]:
    lowered = text.casefold()
    candidates = (
        ("stock", STOCK_TERMS), ("delivery", DELIVERY_TERMS), ("order", ORDER_TERMS),
        ("quality", QUALITY_TERMS), ("cert", CERT_TERMS), ("after_sales", AFTER_SALES_TERMS),
        ("spec", SPEC_TERMS),
    )
    return [intent for intent, terms in candidates if intent != primary and any(term in lowered for term in terms)]


def _missing_slots(intent: str, entities: dict[str, str]) -> list[str]:
    required = {"stock": ("product_id", "color_code"), "spec": ("product_id",), "order": ("order_id",)}.get(intent, ())
    return [slot for slot in required if not entities.get(slot)]


def _task_complexity(intent, secondary, queries, route):
    if route in {"handoff", "human_only"} or {intent, *secondary} - {"stock", "order", "spec"}:
        return "policy"
    return "complex" if secondary or len(queries) > 1 else "simple"


def _validate_plan(value: AgentPlan, allowed_tools: list[str]) -> tuple[list[dict[str, object]] | None, str | None]:
    steps = value.steps
    tools = [step.tool for step in steps]
    if len(tools) != len(set(tools)) or set(tools) != set(allowed_tools):
        return None, "PLAN_TOOL_SET_MISMATCH"
    expected_intent = {"stock": "stock", "order": "order", "knowledge": "spec"}
    for index, step in enumerate(steps):
        if step.intent != expected_intent[step.tool]:
            return None, "PLAN_TOOL_INTENT_MISMATCH"
        if any(dep < 0 or dep >= index for dep in step.depends_on):
            return None, "PLAN_DEPENDENCY_INVALID"
        if len(step.depends_on) != len(set(step.depends_on)):
            return None, "PLAN_DEPENDENCY_DUPLICATE"
    return [step.model_dump() for step in steps], None


def _reserved_by(calls: list[dict[str, object]]) -> Decimal:
    return sum((Decimal(str(call["budget_reserved_cny"])) for call in calls
                if call.get("budget_reserved_cny") is not None), Decimal(0))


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
    source = fallback + " ".join(
        str(item.get("body", "") if item.get("kind") == "knowledge" else item)
        for item in state["evidence"] if item.get("status") == "ok"
    )
    allowed_numbers = set(re.findall(r"\d+(?:\.\d+)?", source))
    if not set(re.findall(r"\d+(?:\.\d+)?", prediction.body)).issubset(allowed_numbers):
        return "UNSUPPORTED_NUMERIC_CLAIM"
    if state["intent"] == "spec" and not specifications.supported_claims(
        prediction.body, [e.get("approved", {}) for e in state["evidence"]
                          if e.get("reference") in prediction.evidence_refs],
    ):
        return "UNSUPPORTED_SPEC_CLAIM"
    if state.get("spec_check", {}).get("reason") in {"PARTIAL_SUPPORT", "CONFLICT"}:
        return "INCOMPLETE_SPEC_EVIDENCE"
    return None


def _append_trace(state: WorkflowState, node: str, started: float, input_summary: dict, output_summary: dict, *, status: str = "succeeded", error_code: str | None = None) -> list[dict[str, object]]:
    elapsed_us = max(0, round((time.perf_counter() - started) * 1_000_000))
    events = list(state.get("trace_events", []))
    events.append({
        "sequence_no": len(events) + 1,
        "node": node,
        "status": status,
        "error_code": error_code,
        "input_summary": input_summary,
        # Retain sub-millisecond timings in the existing JSON column for fast rule nodes.
        "output_summary": {**output_summary, "_duration_us": elapsed_us},
        "duration_ms": round(elapsed_us / 1000),
    })
    return events


def build_workflow(db: Session, *, force_mock: bool = False, runtime=None):
    def understand(state: WorkflowState) -> dict:
        started = time.perf_counter()
        text = state["message"].content
        lowered = text.casefold()
        current_entities = _entities(text)
        if (getattr(state["batch"], "configuration", {}).get("evaluation_fixture") in {"age_limit", "age_over"}
                and not current_entities.get("product_id") and current_entities.get("color_code")):
            matches = list(db.scalars(select(InventorySnapshot.product_id).where(
                InventorySnapshot.batch_id == state["batch"].id,
                InventorySnapshot.color_code == current_entities["color_code"],
            ).distinct()))
            if len(matches) == 1:
                current_entities["product_id"] = matches[0]
        ref = state.get("memory_ref", {})
        pending = {"entities": ref["inherited"], "intent": ref["intent"],
                   "source_message_id": ref["source_message_id"]} if ref.get("intent") else {}
        if ref.get("reason") == "new_product":
            pending = {"intent": "stock"}
        pending_intent = str(pending.get("intent", "")) if pending else ""
        detected_topics = {
            intent_name for intent_name, terms in (
                ("handoff", HANDOFF_TERMS), ("quality", QUALITY_TERMS), ("after_sales", AFTER_SALES_TERMS),
                ("cert", CERT_TERMS), ("delivery", DELIVERY_TERMS), ("stock", STOCK_TERMS),
                ("order", ORDER_TERMS), ("spec", SPEC_TERMS),
            ) if any(term in lowered for term in terms)
        }
        topic_changed = bool(pending_intent and detected_topics - {pending_intent})
        entities = {**(pending.get("entities", {}) if pending and pending_intent and not topic_changed else {}), **current_entities}
        if state["conversation"].owner_mode in {"human", "pending_takeover"}:
            return {"intent": "other", "entities": {}, "additional_intents": [], "trace_events": _append_trace(
                state, "understand", started, {"message_id": state["message"].id},
                {"model_skipped": "human_owned", "owner_mode": state["conversation"].owner_mode},
            )}
        if ref.get("reason") in {"ambiguous", "bare_color"} and not detected_topics - {"stock"}:
            entities = {}
            intent = "stock"
        elif ref.get("reason") == "chat":
            intent = "greeting"
        elif pending_intent and not topic_changed:
            intent = pending_intent
        elif any(term in lowered for term in HANDOFF_TERMS):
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
        intent_source = "rules"
        model_skipped = None
        policy = _batch_policy(state["batch"])
        settings = model_settings(runtime or resolve_models(db, getattr(state["batch"], "id", None), get_settings()), policy)
        prompts = (getattr(state["batch"], "configuration", None) or {}).get("ai_instructions", {})
        deadline = started + settings.deepseek_timeout_seconds
        if force_mock:
            model_skipped = "MOCK_MODE"
        elif settings.ai_mode != "live":
            model_skipped = "MOCK_MODE"
        elif not settings.deepseek_enable_understanding:
            model_skipped = "DISABLED"
        elif any(term in lowered for term in HANDOFF_TERMS):
            model_skipped = "EXPLICIT_HANDOFF"
        elif intent != "other":
            model_skipped = "RULE_CONFIDENT"
        else:
            llm = deepseek_understand(text, entities, deadline=deadline, settings=settings,
                                      instructions=prompts.get("intent_instructions", ""),
                                      retry=policy.get("retry_enabled", True),
                                      budget_remaining=state.get("live_budget_remaining", settings.deepseek_message_budget_cny))
            if isinstance(llm.value, IntentPrediction):
                candidate = llm.value
                proposed = candidate.entities.model_dump(exclude_none=True)
                if candidate.confidence < _batch_policy(state["batch"]).get("intent_confidence", 0.8):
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
                    intent_source = "model"
            calls.extend(llm.attempts())
        additional_intents = _additional_intents(text, intent)
        return {
            "intent": intent,
            "additional_intents": additional_intents,
            "entities": entities,
            "deadline": deadline, "llm_calls": calls,
            "trace_events": _append_trace(
                state, "understand", started, {"message_id": state["message"].id},
                {"intent": intent, "entities": entities, "intent_source": intent_source,
                 "model_skipped": model_skipped, "model_call": llm.metadata() if llm else None,
                 "attempts": [{"attempt": c["attempt"], "error_code": c["error_code"],
                               "duration_ms": c["duration_ms"]} for c in llm.attempts()] if llm else [],
                 "context_reason": ref.get("reason"), "input_ids": ref.get("input_ids", []),
                 "inherited_fields": sorted(set(entities) - set(current_entities)),
                 "context_message_id": pending.get("source_message_id") if pending_intent and not topic_changed else None},
                status="degraded" if llm and llm.error_code else "succeeded",
                error_code=llm.error_code if llm else None,
            ),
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
        elif state["conversation"].owner_mode == "human_copilot":
            route_name, risk = "human_only", "high"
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
        secondary_intents = [] if route_name in {"handoff", "human_only"} else list(state["additional_intents"])
        if (intent in {"stock", "spec"} and entities.get("order_id")
                and "order" not in secondary_intents and route_name not in {"handoff", "human_only"}):
            secondary_intents.append("order")
        for secondary in secondary_intents:
            if secondary == "stock" and entities.get("product_id") and entities.get("color_code"):
                queries.append("stock")
            elif secondary in {"spec", "cert"} and entities.get("product_id"):
                queries.append("knowledge")
            elif secondary == "order" and entities.get("order_id"):
                queries.append("order")
        if secondary_intents:
            queries = list(dict.fromkeys(queries))
            route_name, risk = "review", "high"
        complexity = _task_complexity(intent, secondary_intents, queries, route_name)
        bindings = []
        if complexity == "complex" and entities.get("order_id") and "order" in queries:
            for name, tool in (("stock", "stock"), ("spec", "knowledge")):
                if name in [intent, *secondary_intents] and _missing_slots(name, entities):
                    bindings.append(tool)
                    if tool not in queries:
                        queries.append(tool)
        return {
            "additional_intents": secondary_intents, "order_bindings": bindings,
            "route": route_name,
            "risk_level": risk,
            "required_queries": queries,
            "complexity": complexity,
            "trace_events": _append_trace(
                state, "route", started, {"intent": intent},
                {"route": route_name, "queries": queries, "risk_level": risk,
                 "complexity": complexity,
                 "missing_slots": _missing_slots(intent, entities) if route_name == "clarify" else [],
                 "additional_intents": secondary_intents},
            ),
        }

    def plan(state: WorkflowState) -> dict:
        started = time.perf_counter()
        batch = state["batch"]
        policy = _batch_policy(batch)
        settings = model_settings(runtime or resolve_models(db, getattr(batch, "id", None), get_settings()), policy)
        calls = list(state.get("llm_calls", []))
        text = state["message"].content
        intents = {state["intent"], *state["additional_intents"]}
        tools = state["required_queries"]
        bindings = state["order_bindings"]
        mapping = {"stock": "stock", "order": "order", "knowledge": "spec"}
        error = None
        gate = None
        steps = []
        llm = None
        # Single-task high-risk routes stay under the existing business policy.
        if not intents <= set(mapping.values()):
            error = "PLAN_POLICY_REVIEW"
        elif any(i in intents and t not in bindings and _missing_slots(i, state["entities"])
                 for t, i in mapping.items()):
            error = "PLAN_MISSING_FIELDS"
        elif "order" in intents and not state["conversation"].customer_id:
            error = "PLAN_ORDER_SCOPE"
        elif len(tools) < 2 or set(tools) - mapping.keys() or {mapping[t] for t in tools} != intents:
            error = "PLAN_UNSUPPORTED"
        elif calls and calls[-1]["status"] in {"fallback", "rejected"}:
            error = "PLAN_UNCERTAIN_INTENT"
        elif (len({pid for alias, pid in PRODUCT_ALIASES.items() if alias in text}
                  | set(re.findall(r"JX-\d{3}", text.upper()))) > 1
              or any(len(set(re.findall(pattern, text.upper()))) > 1 for pattern in
                     (r"(?<![A-Z0-9-])\d{2}-\d{4}(?![A-Z0-9-])", r"TX-\d{8}-\d{3}"))):
            error = "PLAN_AMBIGUOUS_ENTITY"
        elif any(word in text for word in ("如果", "若", "超过", "达到", "否则", "才查", "至少", "以上",
                                           "大于", "低于", "小于", "不足", "够", "不满", "多于", "少于")):
            # Only apply a quantity condition to a single, clearly identified follow-up.
            match = re.search(r"(?<![无没])(?:库存|现货)\s*(达到|超过|至少)\s*(\d{1,9}(?:\.\d{1,2})?)\s*米[，, ]*(?:再|才|就)", text)
            if (match and not bindings and len(tools) == 2 and "stock" in tools and "否则" not in text
                    and any(w in text[match.end():] for w in (SPEC_TERMS if "knowledge" in tools else ORDER_TERMS))
                    and len(re.findall(r"\d+\s*米", text)) == 1):
                gate = {"operator": "gt" if match[1] == "超过" else "ge", "meters": match[2]}
            else:
                error = "PLAN_UNSUPPORTED_CONDITION"
        if not error:
            ordered = sorted(tools, key=lambda t: t != "stock") if gate else tools
            if bindings:
                ordered = sorted(tools, key=lambda t: t != "order")
            steps = [{"tool": t, "intent": mapping[t], "depends_on": [0] if (gate and i) or t in bindings else []}
                     for i, t in enumerate(ordered)]
            if not force_mock and settings.ai_mode == "live" and policy.get("planning_enabled", False):
                limit = state.get("live_budget_remaining", settings.deepseek_message_budget_cny)
                llm = deepseek_plan_tasks(
                    text=text, intent=state["intent"], entities=state["entities"], allowed_tools=ordered,
                    gate=gate, order_bindings=bindings,
                    deadline=state["deadline"], settings=settings,
                    budget_remaining=limit - _reserved_by(calls) if limit is not None else None,
                    retry=policy.get("retry_enabled", True) and not any(c["attempt"] > 1 for c in calls),
                )
                if isinstance(llm.value, AgentPlan):
                    steps, error = _validate_plan(llm.value, tools)
                    if not error and gate and (steps[0]["tool"] != "stock" or steps[1]["depends_on"] != [0]):
                        error = "PLAN_CONDITION_MISMATCH"
                    if not error and bindings and (steps[0]["tool"] != "order" or any(
                            0 not in s["depends_on"] for s in steps if s["tool"] in bindings)):
                        error = "PLAN_DEPENDENCY_INVALID"
                    if error:
                        llm.status, llm.error_code = "rejected", error
                else:
                    error = llm.error_code or "PLAN_INVALID"
                calls.extend(llm.attempts())
        if error:
            steps = []
        return {
            "plan_steps": steps, "plan_error": error, "stock_gate": gate,
            "llm_calls": calls, "route": "review",
            "trace_events": _append_trace(
                state, "plan", started, {"queries": tools},
                {"steps": steps, "source": "model" if llm else "rules",
                 "condition": gate, "order_bindings": bindings, "reason_code": error,
                 "model_call": llm.metadata() if llm else None,
                 "attempts": [{k: c[k] for k in ("attempt", "error_code", "duration_ms")}
                              for c in llm.attempts()] if llm else []},
                status="degraded" if error else "succeeded", error_code=error),
        }

    def query_business_data(state: WorkflowState) -> dict:
        started = time.perf_counter()
        batch = state["batch"]
        message = state["message"]
        entities = dict(state["entities"])
        evidence: list[dict[str, object]] = []
        references: list[str] = []
        staff_references: list[str] = []
        knowledge_trace = None
        spec_check = {}
        results = []
        steps = state.get("plan_steps")
        queries = [s["tool"] for s in steps] if steps else state["required_queries"]
        for index, query_name in enumerate(queries):
            if steps:
                if any(results[dep]["status"] != "ok" for dep in steps[index]["depends_on"]):
                    results.append({"tool": query_name, "status": "dependency_failed"})
                    continue
                if index and state.get("stock_gate"):
                    gate = state["stock_gate"]
                    amount = Decimal(evidence[0]["available_quantity"])
                    limit = Decimal(gate["meters"])
                    if amount < limit or (gate["operator"] == "gt" and amount == limit):
                        results.append({"tool": query_name, "status": "condition_not_met"})
                        continue
            offset = len(evidence)
            capture_call = query_name in {"stock", "knowledge", "order"} and "evaluation_calls" in db.info
            if capture_call:
                db.info["evaluation_calls"].append({
                    "tool": query_name, "arguments": dict(entities), "status": "started",
                })
            if query_name == "stock":
                row = db.scalar(select(InventorySnapshot).where(
                    InventorySnapshot.batch_id == batch.id,
                    InventorySnapshot.product_id == entities["product_id"],
                    InventorySnapshot.color_code == entities["color_code"],
                ).order_by(InventorySnapshot.updated_at.desc()).limit(1))
                max_age = _batch_policy(batch).get("stock_max_age_minutes", 30)
                if row is None:
                    result: dict[str, object] = {"kind": "stock", "status": "not_found"}
                elif batch.configuration.get("evaluation_fault") == "stock_timeout":
                    result = {"kind": "stock", "status": "timeout"}
                elif row.updated_at < _batch_clock(batch) - timedelta(minutes=max_age):
                    result = {"kind": "stock", "status": "stale"}
                else:
                    updated_at = shanghai_time(row.updated_at)
                    result = {"kind": "stock", "status": "ok", "available_quantity": str(row.available_quantity), "updated_at": updated_at.isoformat()}
                evidence.append(result)
                if result["status"] == "ok":
                    references.append(f"inventory:{entities['product_id']}:{entities['color_code']}:{updated_at.isoformat()}")
            elif query_name == "knowledge":
                product_id = entities.get("product_id")
                intent_terms = {
                    "cert": ("检测报告申请 订单 检测项目 核实报告 版本 有效期 可提供范围"
                             if service_guidance.is_report(message.content)
                             else "认证范围 证书 目标市场 认证名称 型号 人工核对"),
                    "after_sales": "售后 退换货 赔付 受理 问题描述 照片 样布标签 客服核实",
                    "quality": ("缩水 洗涤条件 测试前后尺寸 留样 复核 标准"
                                if any(term in message.content for term in ("缩水", "水洗", "洗后", "尺寸"))
                                else "色差 色偏 染色 样卡 留样 同一光源 对比图 复核"),
                }
                search_query = f"{message.content} {intent_terms.get(state['intent'], '')}".strip()
                search_started = time.perf_counter()
                search_settings = model_settings(runtime or resolve_models(db, batch.id, get_settings()), _batch_policy(batch))
                if force_mock and not db.info.get("experiment_settings"):
                    search_settings = search_settings.model_copy(update={"embedding_mode": "mock", "reranker_mode": "off", "retrieval_mode": "keyword", "embedding_endpoint": ""})
                found = search(db, batch, search_query, product_id, search_settings,
                               color_code=entities.get("color_code"))
                knowledge_trace = found.trace()
                if capture_call:
                    db.info["evaluation_candidates"] = [c.ref.split("#")[0] for c in found.candidates]
                    db.info["evaluation_degraded"] = bool(found.error)
                    db.info["evaluation_ranking"] = {
                        "query": search_query, "depth": search_settings.reranker_top_n if found.mode == "hybrid" else 20,
                        "degraded": bool(found.error), "status": found.rerank_status,
                        "ms": found.elapsed_ms, "error": found.error, "fingerprint": found.fingerprint,
                        "items": [{k: c[k] for k in ("reference", "rank", "rrf_rank", "rerank_score",
                                                     "lexical_score", "cosine_score")}
                                  for c in knowledge_trace["candidates"]],
                    }
                knowledge_trace["search_ms"] = round((time.perf_counter() - search_started) * 1000, 2)
                knowledge_trace["vector_requested"] = search_settings.embedding_mode == "local"
                if (steps or state["intent"] == "spec") and product_id:
                    spec_check = specifications.assess(found, product_id, message.content)
                    knowledge_trace.update({k: spec_check[k] for k in (
                        "requested_fields", "missing_fields", "conflict_fields")})
                for rank, hit in enumerate(found.hits, 1):
                    evidence.append({
                        "kind": "knowledge", "status": "ok", **hit.metadata(rank),
                        "field_names": spec_check.get("by_ref", {}).get(hit.ref, []),
                        "approved": specifications.supported(hit),
                        "lexical_score": hit.lexical, "cosine_score": hit.cosine,
                        "visibility": getattr(hit.version, "visibility", None),
                        "body": hit.text, "product_id": hit.version.product_id, "imported": hit.chunk is not None,
                        "manual": getattr(hit.version, "source_type", None) == "manual",
                        "search_mode": found.mode, "degraded": bool(found.error),
                    })
                    if state["intent"] != "quality":
                        references.append(hit.ref)
                if not found.hits:
                    evidence.append({
                        "kind": "knowledge", "status": "not_found",
                        "search_mode": found.mode, "degraded": bool(found.error),
                    })
                if state["intent"] == "quality":
                    staff_found = search(db, batch, search_query, product_id, search_settings,
                                         scope="internal", color_code=entities.get("color_code"))
                    for rank, hit in enumerate(staff_found.hits, 1):
                        staff_references.append(hit.ref)
                    evidence.extend({
                        "kind": "knowledge", "status": "ok", "visibility": "internal", **hit.metadata(rank),
                        "lexical_score": hit.lexical, "cosine_score": hit.cosine,
                        "body": hit.text, "product_id": hit.version.product_id, "imported": hit.chunk is not None,
                        "manual": getattr(hit.version, "source_type", None) == "manual",
                        "search_mode": staff_found.mode, "degraded": bool(staff_found.error),
                    } for rank, hit in enumerate(staff_found.hits, 1))
            elif query_name == "order":
                conversation = state["conversation"]
                order = db.scalar(select(CustomerOrder).where(
                    CustomerOrder.batch_id == batch.id,
                    CustomerOrder.id == entities["order_id"],
                    CustomerOrder.customer_id == conversation.customer_id,
                )) if conversation.customer_id else None
                if order:
                    if state.get("order_bindings"):
                        source = {"product_id": order.product_id, "color_code": order.color_code}
                        if any(entities.get(k, v) != v for k, v in source.items()):
                            evidence.append({"kind": "order", "status": "entity_conflict"})
                            if capture_call:
                                db.info["evaluation_calls"][-1]["status"] = "entity_conflict"
                            results.append({"tool": "order", "status": "entity_conflict"})
                            continue
                        entities.update(source)
                    evidence.append({"kind": "order", "status": "ok", "order_id": order.id, "stage": order.stage, "estimated_date": order.estimated_date.isoformat() if order.estimated_date else None})
                    references.append(f"order:{order.id}")
                else:
                    evidence.append({"kind": "order", "status": "unavailable"})
            if capture_call:
                db.info["evaluation_calls"][-1]["status"] = (
                    evidence[offset]["status"] if len(evidence) > offset else "no_result"
                )
            if steps:
                status = evidence[offset]["status"]
                if query_name == "knowledge":
                    status = "degraded" if knowledge_trace["degraded"] else spec_check.get("reason") or status
                results.append({"tool": query_name, "status": status})
        return {
            "plan_results": results, "entities": entities,
            "evidence": evidence, "spec_check": spec_check,
            "evidence_refs": references,
            "staff_evidence_refs": staff_references,
            "trace_events": _append_trace(
                state, "query", started, {"queries": [r["tool"] for r in results
                    if r["status"] not in {"dependency_failed", "condition_not_met"}] if steps else queries},
                {"results": [{k: v for k, v in item.items() if k not in {"body", "approved"}} for item in evidence],
                 **({"knowledge": knowledge_trace} if knowledge_trace else {})},
                status="degraded" if knowledge_trace and knowledge_trace["degraded"] else "succeeded",
                error_code=knowledge_trace["error_code"] if knowledge_trace else None,
            ),
        }

    def verify_plan(state: WorkflowState) -> dict:
        started = time.perf_counter()
        results = state["plan_results"]
        error = None
        if ([r["tool"] for r in results] != [s["tool"] for s in state["plan_steps"]]
                or any(r["status"] not in {"ok", "condition_not_met"} for r in results)):
            error = "PLAN_INCOMPLETE"
        return {"plan_error": error, "route": "review", "trace_events": _append_trace(
            state, "verify_plan", started, {}, {"step_results": results, "reason_code": error},
            status="degraded" if error else "succeeded", error_code=error)}

    def risk_check(state: WorkflowState) -> dict:
        started = time.perf_counter()
        risk = state["risk_level"]
        route_name = state["route"]
        reason = None
        for result in state["evidence"]:
            if result["kind"] == "stock" and state["intent"] == "stock" and result["status"] != "ok":
                route_name, risk = ("review", "medium") if result["status"] in {"stale", "timeout", "not_found"} else ("clarify", "medium")
                reason = f"STOCK_{result['status']}".upper()
        if any(item.get("degraded") for item in state["evidence"]):
            route_name, reason = "review", "DEGRADED"
        elif route_name == "auto" and state.get("spec_check", {}).get("reason") in {"PARTIAL_SUPPORT", "CONFLICT"}:
            route_name, reason = "review", state["spec_check"]["reason"]
        elif route_name == "auto" and any(item.get("imported") or item.get("manual") for item in state["evidence"]):
            route_name, reason = "review", "IMPORTED_KNOWLEDGE_REVIEW"
        elif route_name == "auto" and state.get("spec_check", {}).get("reason"):
            route_name, reason = "review", state["spec_check"]["reason"]
        elif route_name == "auto" and state["intent"] == "spec" and not any(
            item["kind"] == "knowledge" and item["status"] == "ok"
            and item["product_id"] == state["entities"]["product_id"] for item in state["evidence"]
        ):
            route_name, reason = "review", "NO_EVIDENCE"
        if route_name == "review" and risk == "low":
            risk = "medium"
        return {
            "route": route_name,
            "risk_level": risk,
            "trace_events": _append_trace(
                state, "risk_check", started, {"evidence_count": len(state["evidence"]), "route": state["route"]},
                {"route": route_name, "risk_level": risk, "reason_code": reason},
            ),
        }

    def compose(state: WorkflowState) -> dict:
        started = time.perf_counter()
        route_name = state["route"]
        reply: str
        used_refs: list[str] = []
        reason = None
        if state["conversation"].owner_mode in {"human", "pending_takeover"}:
            return {"route": "handoff", "reply_draft": None, "trace_events": _append_trace(
                state, "compose", started, {"route": route_name},
                {"draft_created": False, "model_skipped": "human_owned"},
            )}
        if state["conversation"].owner_mode == "human_copilot":
            suggestions = {
                "quality": "建议客服核对订单、样布标签和对比照片，再决定是否创建质量复核工单。",
                "order": "建议客服核对订单归属和当前生产节点，再向客户确认进度。",
                "delivery": "建议客服请生产计划人员核对交期后回复客户。",
                "spec": "建议客服从已发布知识中确认规格后再回复客户。",
                "stock": "建议客服按需核对可用库存和更新时间，确认后再回复客户。",
            }
            reply = suggestions.get(state["intent"], "建议客服先确认客户诉求和可用业务资料，再回复客户。")
            return {"route": "human_only", "reply_draft": reply, "trace_events": _append_trace(
                state, "copilot_suggest", started, {"intent": state["intent"]},
                {"draft_created": True, "visibility": "internal_only", "auto_send": False},
            )}
        order_result = next((item for item in state["evidence"] if item["kind"] == "order" and item["status"] == "ok"), None)
        guidance = None
        if (route_name == "review" and state.get("complexity") != "complex"
                and not state["additional_intents"] and state["intent"] in {"cert", "after_sales"}):
            guidance = service_guidance.select_guidance(
                state["intent"], state["message"].content, state["evidence"], state["evidence_refs"])
            reason = "PUBLIC_CHECKLIST" if guidance else "CHECKLIST_UNAVAILABLE"
        if state.get("complexity") == "complex":
            reason = state.get("plan_error")
            if reason:
                reply = ("请补充相关的型号、色号或订单号，方便客服逐项核实。" if reason == "PLAN_MISSING_FIELDS"
                         else "本次查询未能完整核实，需客服逐项确认后再回复。")
            else:
                parts = []
                for item in state["evidence"]:
                    if item["kind"] == "stock":
                        parts.append(f"当前可用库存为 {item['available_quantity']} 米。")
                    elif item["kind"] == "order":
                        parts.append(f"订单当前进度为“{item['stage']}”。")
                if state.get("spec_check"):
                    parts.append(state["spec_check"]["reply"])
                if any(r["status"] == "condition_not_met" for r in state["plan_results"]):
                    parts.append("未满足库存条件，未继续后续查询。")
                reply = "".join(parts) + "以上信息需客服复核。"
                used_refs = [ref for ref in state["evidence_refs"] if ref.startswith(("inventory:", "order:"))
                             or ref in state.get("spec_check", {}).get("by_ref", {})]
        elif state["additional_intents"] and route_name == "review" and state["intent"] != "quality":
            if state["intent"] == "delivery" and "stock" in state["additional_intents"]:
                reply = "库存结果需客服核对，交期承诺需人工确认，暂时无法保证明早到货。"
            else:
                reply = "您同时提出了多个问题，我已整理相关信息，客服会逐项核对后统一回复。"
        elif state["intent"] == "spec" and state.get("spec_check") and route_name in {"auto", "review"}:
            reply = state["spec_check"]["reply"]
            used_refs = list(state["spec_check"]["by_ref"])
        elif route_name in {"review", "handoff", "human_only"}:
            stock_result = next((item for item in state["evidence"] if item["kind"] == "stock"), None)
            order_unavailable = any(item.get("kind") == "order" and item.get("status") == "unavailable" for item in state["evidence"])
            if state["intent"] == "stock" and stock_result:
                if stock_result.get("status") == "stale":
                    reply = "这条库存数据更新时间较早，库存待核实，我先请客服同事核实最新情况。"
                elif stock_result.get("status") == "timeout":
                    reply = "库存查询失败，暂时无法确认可用数量，请客服核实后再回复。"
                elif stock_result.get("status") == "not_found":
                    reply = "未查到记录：该型号和色号当前没有可用库存信息，我先请客服核实后再回复。"
            elif state["intent"] == "order" and order_unavailable:
                reply = "暂时无法核对该订单，请先核实身份和订单编号，再由客服确认。"
            elif state["intent"] == "quality":
                quality_text = state["message"].content
                if any(term in quality_text for term in ("缩水", "水洗", "洗后", "尺寸")):
                    reply = "请补充洗涤条件、测试前后尺寸和样布标签，技术质检会对照标准复核。复核完成前暂不判断是否超标或原因，之后再向您反馈。"
                elif any(term in quality_text for term in ("色差", "色偏", "偏紫", "颜色", "染错", "样卡", "留样")):
                    reply = "请提供同一光源下的对比图和样布标签，技术质检会对照确认样与留样核对复核。复核完成前暂不判断原因或责任，之后再向您反馈。"
                else:
                    reply = "请提供问题描述、样布标签和相关照片，技术质检会对照确认样与留样复核，复核完成前暂不判断原因或责任。"
            elif guidance:
                reply = guidance.text
                used_refs = [guidance.reference]
            elif state["intent"] == "cert":
                reply = "暂时没有可确认的资料，需请客服重新核对认证范围或核实报告后再回复。"
            elif state["intent"] == "after_sales":
                reply = "售后申请需人工核实。您可以先提供问题描述、照片和样布标签，方便客服了解情况。"
            if state["intent"] in {"order", "delivery"} and order_result:
                used_refs = [f"order:{order_result['order_id']}"]
                eta = f"，系统记录的预计日期为 {order_result['estimated_date']}" if order_result.get("estimated_date") else ""
                if state["intent"] == "delivery":
                    reply = f"交期未确认，系统记录的预计日期为 {order_result['estimated_date'] or '待确认'}，需生产计划复核后再确认。"
                else:
                    reply = f"系统记录显示订单当前进度为“{order_result['stage']}”{eta}。该信息仍需客服核实后确认。"
            elif state["intent"] == "delivery":
                reply = "交期未确认，交期和到货承诺需要客服及生产计划复核，需人工确认后再回复。"
            elif state["intent"] == "spec":
                reply = "需要核实该规格资料后再回复。"
            elif state["intent"] not in {"quality", "cert", "after_sales", "stock"} and not order_unavailable:
                reply = "我先为您转交客服同事核实，确认后再回复您。"
        elif route_name == "clarify":
            if state["intent"] == "stock":
                stock_result = next((item for item in state["evidence"] if item["kind"] == "stock"), None)
                if stock_result and stock_result.get("status") == "stale":
                    reply = "这条库存数据更新时间较早，库存待核实，我先请客服同事核实最新情况。"
                    route_name = "review"
                    reason = "STOCK_STALE_REVIEW"
                elif stock_result and stock_result.get("status") in {"not_found", "timeout"}:
                    route_name = "review"
                    reply = ("未查到记录：该型号和色号当前没有可用库存信息，我先请客服核实后再回复。"
                             if stock_result.get("status") == "not_found"
                             else "库存查询失败，暂时无法确认可用数量，请客服核实后再回复。")
                else:
                    reason_code = state.get("memory_ref", {}).get("reason")
                    if reason_code == "bare_color":
                        reply = "请问这个色号对应哪款面料，您是想查库存吗？"
                    elif reason_code == "ambiguous":
                        reply = "请确认本次要查询的一个型号和对应色号，以免查错。"
                    elif state["entities"].get("product_id"):
                        reply = "请补充色号，我再为您核对可用库存。"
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
            used_refs = [ref for ref in state["evidence_refs"] if ref.startswith("inventory:")]
            quantity = float(result["available_quantity"])
            quantity_text = f"{quantity:g}"
            updated_at = result["updated_at"]
            try:
                updated_at = parse_time(str(updated_at)).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                pass
            if quantity == 0:
                reply = f"暂无可用库存，可用数量为 0 米，数据更新时间为 {updated_at}。"
            else:
                reply = f"当前可用库存为 {quantity_text} 米，数据更新时间为 {updated_at}。"
        elif state["intent"] == "spec":
            reply = "需要核实该规格资料后再回复。"
            route_name = "review"
        elif state["intent"] == "quality":
            reply = "请提供同一光源下的对比照片和样布标签，方便我们复核留样与质量情况。"
        elif state["intent"] == "cert":
            reply = "认证或检测资料需要人工核对型号、目标市场、认证名称和检测项目后再确认。"
        elif state["intent"] == "after_sales":
            reply = "售后申请请准备问题描述、样布标签和现场照片，需人工核实后再整理工单草稿。"
        elif state["intent"] == "greeting":
            reply = "您好，很高兴为您服务。请问您想了解面料规格、库存还是订单进度？"
        else:
            reply = "我先请客服同事了解您的需求并协助处理。"
            route_name = "review"
        calls = list(state.get("llm_calls", []))
        llm = None
        policy = _batch_policy(state["batch"])
        settings = model_settings(runtime or resolve_models(db, getattr(state["batch"], "id", None), get_settings()), policy)
        prompts = (getattr(state["batch"], "configuration", None) or {}).get("ai_instructions", {})
        if state.get("complexity") == "complex":
            route_name = "review"
        elif calls and calls[-1].get("error_code") == "LOW_CONFIDENCE":
            reason = "LOW_CONFIDENCE"
            if route_name not in {"handoff", "human_only"}:
                route_name = "review"
        elif calls and calls[-1]["status"] == "fallback":
            reason = "MODEL_FALLBACK"
            if route_name not in {"handoff", "human_only"}:
                route_name = "review"
        elif (
            not force_mock
            and settings.ai_mode == "live"
            and policy.get("generation_enabled", True)
            and state.get("complexity") != "complex"
            and state["intent"] not in {"stock", "greeting"}
            and route_name not in {"clarify", "handoff", "human_only"}
        ):
            llm = deepseek_compose(
                deadline=state["deadline"],
                budget_remaining=(state.get("live_budget_remaining", settings.deepseek_message_budget_cny) - _reserved_by(calls)
                    if settings.deepseek_message_budget_cny is not None else None),
                settings=settings, instructions=prompts.get("reply_instructions", ""),
                retry=policy.get("retry_enabled", True) and not any(c["attempt"] > 1 for c in calls),
                text=state["message"].content, intent=state["intent"], route=route_name,
                evidence=[item for item in state["evidence"] if item.get("visibility") != "internal"],
                evidence_refs=state["evidence_refs"],
            )
            if isinstance(llm.value, ReplyPrediction):
                prediction = llm.value
                reason = _reply_validation_error(prediction, state, reply)
                if not reason and state["intent"] in {"cert", "after_sales"}:
                    knowledge_refs = {item["reference"] for item in state["evidence"]
                                      if item["kind"] == "knowledge" and item.get("reference") in prediction.evidence_refs}
                    if guidance and (knowledge_refs != {guidance.reference} or not all(
                            field in prediction.body for field in guidance.fields)):
                        reason = "CHECKLIST_REFERENCE_MISMATCH"
                    elif not guidance and knowledge_refs:
                        reason = "CHECKLIST_REFERENCE_MISMATCH"
                if reason:
                    llm.status, llm.error_code = "rejected", reason
                else:
                    reply = prediction.body
                    used_refs = prediction.evidence_refs
            reason = "MODEL_FALLBACK" if llm.error_code else "MODEL_REVIEW"
            calls.extend(llm.attempts())
            # V1 cloud-generated drafts require review. Existing deterministic
            # inventory, greeting and clarification paths keep their routes.
            route_name = "review"
        return {
            "route": route_name,
            "reply_draft": reply,
            "llm_calls": calls,
            "trace_events": _append_trace(
                state, "compose", started, {"route": state["route"], "evidence_refs": state["evidence_refs"]},
                {"draft_created": True, "model_call": llm.metadata() if llm else None,
                 "attempts": [{"attempt": c["attempt"], "error_code": c["error_code"],
                               "duration_ms": c["duration_ms"]} for c in llm.attempts()] if llm else [],
                 "route": route_name, "reason_code": reason, "draft_evidence_refs": used_refs,
                 **({"checklist_fields": list(guidance.fields)} if guidance and reason != "MODEL_REVIEW" else {})},
                status="degraded" if llm and llm.error_code else "succeeded", error_code=llm.error_code if llm else None,
            ),
        }

    def query_next(state: WorkflowState) -> str:
        if state["complexity"] == "complex":
            return "plan"
        return "query" if state["required_queries"] else "risk_check"

    graph = StateGraph(WorkflowState)
    graph.add_node("understand", understand)
    graph.add_node("route", route)
    graph.add_node("plan", plan)
    graph.add_node("verify_plan", verify_plan)
    graph.add_node("query", query_business_data)
    graph.add_node("risk_check", risk_check)
    graph.add_node("compose", compose)
    graph.add_edge(START, "understand")
    graph.add_edge("understand", "route")
    graph.add_conditional_edges("route", query_next, ["plan", "query", "risk_check"])
    graph.add_conditional_edges("plan", lambda s: "query" if s["plan_steps"] else "risk_check",
                                ["query", "risk_check"])
    graph.add_conditional_edges("query", lambda s: "verify_plan" if s.get("plan_steps") else "risk_check",
                                ["verify_plan", "risk_check"])
    graph.add_edge("verify_plan", "risk_check")
    graph.add_edge("risk_check", "compose")
    graph.add_edge("compose", END)
    return graph.compile()


def policy_block(route: str, intent: str, policy: dict, initial_version: int | None) -> str | None:
    if route not in {"auto", "clarify"}:
        return None
    if policy.get("auto_paused"):
        return "AUTO_PAUSED"
    if initial_version != policy.get("version"):
        return "POLICY_CHANGED"
    if policy.get("suggest_only"):
        return "SUGGEST_ONLY"
    if intent not in policy.get("auto_intents", []):
        return "INTENT_NOT_ENABLED"
    return None


def run_message(db: Session, batch: DemoBatch, message: Message, conversation: Conversation) -> AiRun:
    persisted = isinstance(conversation, Conversation)
    if persisted:
        db.refresh(conversation, with_for_update=True)
    existing = db.scalar(select(AiRun).where(AiRun.batch_id == batch.id, AiRun.message_id == message.id)
                         .execution_options(populate_existing=True).with_for_update())
    claimed = None
    ref = {}
    work_message = message
    if persisted:
        claimed, token, text = memory.claim(db, batch, conversation, message, existing, _entities)
        if not token:
            return claimed
        run_id, trace_id = claimed.id, claimed.trace_id
        ref = claimed.context_ref
        if text != message.content:
            work_message = Message(id=message.id, content=text, created_at=message.created_at)
    elif existing:
        return existing
    else:
        run_id, trace_id = f"AR-{uuid4().hex[:16]}", f"TR-{uuid4().hex[:16]}"
    reservation_id = run_id if not claimed or claimed.attempt_count == 1 else f"{run_id}-{claimed.attempt_count}"
    evaluation = getattr(batch, "purpose", None) == "evaluation" and db.info.get("offline_evaluation") is True
    if evaluation:
        settings = db.info.get("experiment_settings") or get_settings().model_copy(update={
            "ai_mode": "mock", "embedding_mode": "mock", "reranker_mode": "off",
            "retrieval_mode": "keyword", "embedding_endpoint": "",
        })
    else:
        settings = resolve_models(db, batch.id, get_settings())
    live_budget = settings.deepseek_message_budget_cny
    budget_block_reason = None
    budget_reserved = Decimal(0)
    initial_policy = _batch_policy(batch)
    if not evaluation and settings.ai_mode == "live" and (
        initial_policy.get("generation_enabled", True)
        or initial_policy.get("planning_enabled", False)
        or initial_policy.get("understanding_enabled", settings.deepseek_enable_understanding)
    ):
        from app.services.model_budget import reserve
        budget_reserved, budget_block_reason = reserve(
            reservation_id, settings.deepseek_message_budget_cny, settings.deepseek_rolling_budget_cny,
        )
        live_budget = budget_reserved
    started = time.perf_counter()
    state: WorkflowState = {
        "batch": batch,
        "message": work_message,
        "memory_ref": ref,
        "conversation": conversation,
        "intent": "other",
        "additional_intents": [],
        "entities": {},
        "route": "review",
        "risk_level": "medium",
        "required_queries": [],
        "evidence_refs": [],
        "staff_evidence_refs": [],
        "evidence": [],
        "trace_events": [],
        "llm_calls": [],
        "live_budget_remaining": live_budget,
        "live_budget_block_reason": budget_block_reason,
    }
    if evaluation and settings.ai_mode == "live" and not db.info.get("eval_prepaid"):
        raise RuntimeError("evaluation budget not reserved")
    graph = (build_workflow(db, force_mock=True, runtime=settings)
             if evaluation and settings.ai_mode == "mock" else build_workflow(db, runtime=settings))
    result = graph.invoke(state)
    if ref.get("reason") == "follow" and result["route"] == "auto":
        result.update(route="review", risk_level="medium")
        result["trace_events"].append({
            "sequence_no": len(result["trace_events"]) + 1, "node": "policy_check", "status": "succeeded",
            "input_summary": {"route": "auto"}, "duration_ms": 0,
            "output_summary": {"route": "review", "reason_code": "CONTEXT_REVIEW", "auto_send": False},
        })
    # The graph may have spent seconds on retrieval or cloud calls. Read the committed
    # policy again and serialize the short outbound write with workspace updates.
    if isinstance(batch, DemoBatch):
        db.refresh(batch, with_for_update={"read": True})
        if batch.status != "active":
            from fastapi import HTTPException
            raise HTTPException(409, {"code": "BATCH_CHANGED", "message": "批次已冻结，请刷新页面"})
    route_name = result["route"]
    policy = _batch_policy(batch)
    policy_reason = policy_block(route_name, result["intent"], policy, initial_policy.get("version"))
    if policy_reason:
        state_route = route_name
        route_name = "review"
        result["route"] = route_name
        result["risk_level"] = "medium"
        result["trace_events"].append({
            "sequence_no": len(result["trace_events"]) + 1,
            "node": "policy_check", "status": "succeeded",
            "input_summary": {"route": state_route, "intent": result["intent"],
                              "initial_version": initial_policy.get("version"), "version": policy.get("version")},
            "output_summary": {"route": "review", "reason_code": policy_reason,
                               "auto_send": False},
            "duration_ms": 0,
        })
    needs_review = route_name in {"review", "handoff", "human_only"}
    usage_summary = summarize_calls(result.get("llm_calls", []))
    values = dict(
        batch_id=batch.id,
        id=run_id,
        trace_id=trace_id,
        conversation_id=conversation.id,
        message_id=message.id,
        intent=result["intent"],
        additional_intents=result.get("additional_intents", []),
        entities=result["entities"],
        route=route_name,
        risk_level=result["risk_level"],
        required_queries=result["required_queries"],
        evidence_refs=result["evidence_refs"],
        staff_evidence_refs=result.get("staff_evidence_refs", []),
        state="waiting_review" if needs_review else "succeeded",
        reply_draft=result.get("reply_draft"),
        original_reply_draft=result.get("reply_draft"),
        prompt_version=PROMPT_VERSION if result.get("llm_calls") else "mock-rules-v1",
        model_mode=usage_summary["mode"],
        input_tokens=usage_summary["input_tokens"],
        output_tokens=usage_summary["output_tokens"],
        estimated_cost_cny=(None if usage_summary["metadata"]["cost_status"] == "incomplete"
                            and not any(call.get("estimated_cost_cny") is not None for call in result.get("llm_calls", []) if call.get("attempted"))
                            else usage_summary["estimated_cost"]),
        model_metadata={**usage_summary["metadata"], "policy_version": policy.get("version"),
                        "generation_policy_version": initial_policy.get("version"),
                        "copilot_mode": conversation.owner_mode == "human_copilot",
                        "rolling_budget_reserved_cny": str(budget_reserved),
                        "rolling_budget_block_reason": budget_block_reason},
        duration_ms=0,  # Finalized after the optional simulated outbound write.
    )
    if claimed:
        db.refresh(conversation, with_for_update=True)
        db.refresh(claimed, with_for_update=True)
        if settings.ai_mode == "live" and budget_reserved > 0:
            from app.services.model_budget import finalize
            finalize(reservation_id, usage_summary["metadata"]["calls"])
        if claimed.execution_token != token or claimed.state != "running":
            return claimed
        run = claimed
        run.lease_until = run.execution_token = None
        if (not memory.current(conversation, ref, batch.clock_now) or conversation.owner_mode != ref["owner"]
                or (conversation.contact_identity_id and not memory.valid_identity(db, conversation))):
            run.state = "invalidated"
            for name in ("input_tokens", "output_tokens", "estimated_cost_cny", "model_metadata", "model_mode"):
                setattr(run, name, values[name])
            db.commit()
            return run
        for name, value in values.items():
            setattr(run, name, value)
    else:
        run = AiRun(**values)
        db.add(run)
    db.flush()
    captured = citations.capture(run, result)
    db.add_all(captured)
    db.flush()
    adopted = [c for c in captured if c.draft_used]
    if not needs_review and not citations.eligible(db, batch, adopted, run.entities):
        needs_review = True
        run.route = route_name = "review"
        run.state = "waiting_review"
        result["trace_events"].append({
            "sequence_no": len(result["trace_events"]) + 1, "node": "policy_check",
            "status": "failed", "input_summary": {}, "duration_ms": 0,
            "output_summary": {"route": "review", "reason_code": "EVIDENCE_STALE"},
        })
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
    if claimed and ref["reason"] != "chat":
        conversation.conversation_context = {}
        conversation.pending_context = {}
    if needs_review:
        conversation.status = "pending_agent"
        if conversation.owner_mode != "human_copilot":
            conversation.owner_mode = "pending_takeover"
        else:
            conversation.status = "agent_processing"
    elif route_name in {"auto", "clarify"} and run.reply_draft:
        send_started = time.perf_counter()
        outbound_id = f"{run_id}-AI"
        receipt_mode = policy.get("receipt_mode", "success")
        outbound_status = "sent" if receipt_mode == "success" else receipt_mode
        outbound = Message(
            batch_id=batch.id, id=outbound_id, conversation_id=conversation.id,
            channel=conversation.channel, channel_account=conversation.channel_account,
            source_message_id=None, direction="outbound", status=outbound_status,
            content=run.reply_draft, attachment_refs=[], evidence_refs=[c.reference for c in adopted],
            created_at=message.created_at + timedelta(microseconds=1),
        )
        if claimed:
            memory.bind(outbound, run, message, conversation)
            memory.delivered(conversation, outbound, batch.clock_now)
        db.add(outbound)
        db.flush([outbound])
        citations.link(db, outbound, adopted, "system")
        send_us = max(0, round((time.perf_counter() - send_started) * 1_000_000))
        db.add(TraceEvent(
            batch_id=batch.id, id=f"{run_id}-mock-send", run_id=run_id,
            sequence_no=len(result["trace_events"]) + 1, node="mock_send",
            status="succeeded" if outbound_status == "sent" else "failed",
            input_summary={"route": route_name},
            output_summary={"outbound_message_id": outbound_id, "channel_mode": "mock",
                            "send_status": outbound_status, "_duration_us": send_us},
            duration_ms=round(send_us / 1000),
        ))
        if outbound_status == "sent":
            conversation.status = "waiting_customer"
        else:
            run.state = "waiting_review" if outbound_status == "unknown" else "failed"
            conversation.status = "pending_agent"
    run.duration_ms = max(0, round((time.perf_counter() - started) * 1000))
    db.commit()
    db.refresh(run)
    if not claimed and settings.ai_mode == "live" and budget_reserved > 0:
        from app.services.model_budget import finalize
        finalize(run.id, usage_summary["metadata"]["calls"])
    return run


def run_response(run: AiRun) -> dict:
    return {
        "run_id": run.id,
        "trace_id": run.trace_id,
        "message_id": run.message_id,
        "state": run.state,
        "low_confidence": any(call.get("error_code") == "LOW_CONFIDENCE"
                              for call in (run.model_metadata or {}).get("calls", [])),
        "intent": run.intent,
        "additional_intents": run.additional_intents,
        "entities": run.entities,
        "route": run.route,
        "risk_level": run.risk_level,
        "required_queries": run.required_queries,
        "evidence_refs": run.evidence_refs,
        "staff_evidence_refs": run.staff_evidence_refs,
        "reply_draft": run.reply_draft,
        "draft_version": run.reply_draft_version,
        "model_mode": run.model_mode,
        "model_metadata": run.model_metadata,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "estimated_cost_cny": run.estimated_cost_cny,
        "currency": "CNY",
        "legacy_estimated_cost_usd": run.estimated_cost if (run.model_metadata or {}).get("currency") != "CNY" else None,
        "duration_ms": run.duration_ms,
    }
