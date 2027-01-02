"""Compiled DAG execution with per-step evidence and mandatory review."""

import re
import time
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import NotRequired

from langgraph.graph import END
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.agent.planner import (
    ExecutionPlan,
    RequestFrame,
    compile_plan,
    parse_memory_request,
    parse_request,
)
from app.agent.policy import batch_policy
from app.agent.runtime import reserved_by
from app.agent.semantic import Proposal, grounded, resolve_frame
from app.agent.state import WorkflowState
from app.agent.tools.knowledge import query_knowledge
from app.agent.tools.order import query_order
from app.agent.tools.stock import query_stock
from app.agent.trace import append_trace
from app.db.models import Message
from app.services import deepseek
from app.services.service_guidance import select_guidance
from app.services.specifications import LABELS

ROUND_SECONDS = 10
STATEMENT_MS = 3000
SUMMARY_MS = 250


@dataclass(frozen=True)
class AnswerFact:
    step_id: str
    product_id: str
    field: str
    value: str
    unit: str
    reference: str


@dataclass(frozen=True)
class StepResult:
    step_id: str
    tool: str
    status: str
    called: bool
    fact: AnswerFact | None = None
    reason: str = ""


class PlannerState(WorkflowState):
    proposal: NotRequired[Proposal | None]
    execution_meta: NotRequired[dict]
    frame: NotRequired[RequestFrame]
    execution_plan: NotRequired[ExecutionPlan]
    execution_results: NotRequired[list[StepResult]]


def intent_for(topic):
    if topic in LABELS:
        return "spec"
    if topic in ("order", "stock"):
        return topic
    return "cert" if topic == "report_reference" else "quality"


def subject_entities(frame):
    return {
        k: v
        for k, v in dict(
            product_id=frame.product, color_code=frame.color, order_id=frame.order
        ).items()
        if v
    }


def prepare(state, ctx=None):
    start = time.perf_counter()
    batch = state["batch"]
    deadline = start + ROUND_SECONDS
    if ctx is not None:
        settings = ctx.settings_for(batch.id, batch_policy(batch))
        if not ctx.force_mock and settings.ai_mode == "live":
            deadline = start + settings.deepseek_timeout_seconds
        frame, calls, proposal = resolve_frame(state, ctx, deadline)
    else:
        frame, calls, proposal = parse_request(state["message"].content), [], None
    plan = compile_plan(frame)
    topics = list(dict.fromkeys(intent_for(g.topic) for g in frame.goals))
    if frame.order:
        topics.append("order")
    entities = subject_entities(frame)
    indices = {step.id: i for i, step in enumerate(plan.steps)}
    steps = [
        dict(
            id=s.id,
            tool=s.tool,
            topic=s.goal.topic,
            product_id=s.goal.product or frame.product,
            clause=s.goal.clause,
            guard=s.guard,
            branch=s.goal.branch,
            depends_on=[indices[d] for d in s.requires],
        )
        for s in plan.steps
    ]
    condition = frame.condition
    spans = [
        {"start": m.start(), "end": m.end(), "quote": m.group()}
        for m in re.finditer(
            r"JX-[0-9]{3}|TX-[0-9]{8}-[0-9]{3}|[0-9]{2}-[0-9]{4}|不超过|超过|至少|不少于|多于|高于|不到|不足|达到|小于|大于|等于|[0-9]+(?:\.[0-9]+)?米|否则|不然|不要|只查|不是|库存|现货|克重|门幅|成分|检测报告|洗后尺寸|印花套色",
            state["message"].content,
            re.I,
        )
    ]
    if proposal:
        text = state["message"].content
        for item in proposal.goals:
            position = text.find(item.quote)
            spans.append(
                {
                    "start": position,
                    "end": position + len(item.quote),
                    "quote": item.quote,
                    "topic": item.topic,
                }
            )
    summary = dict(
        spans=spans,
        source="semantic" if proposal else "rules",
        resumed=bool(state.get("memory_ref", {}).get("resume_task_id")),
        corrected=frame.corrected,
        model_call=calls[-1] if calls else None,
        steps=steps,
        reason_code=plan.reason,
        status=plan.status,
        condition={"operator": condition.op, "meters": str(condition.meters)}
        if condition
        else None,
    )
    return dict(
        frame=frame,
        proposal=proposal,
        llm_calls=calls,
        execution_meta={
            "missing_color": plan.reason == "missing_color",
            **(
                {"semantic_goals": proposal.model_dump()}
                if proposal and plan.reason == "missing_color"
                else {}
            ),
            "subjects": {},
            "dependencies": [],
        },
        execution_plan=plan,
        entities=entities,
        required_queries=[s.tool for s in plan.steps],
        intent=topics[0] if topics else "other",
        additional_intents=topics[1:],
        risk_level="high",
        route="handoff" if frame.reason == "handoff" else "review",
        deadline=deadline,
        trace_events=append_trace(state, "compile", start, {}, summary),
    )


def knowledge(ctx, state, step, args):
    topic = step.goal.topic
    intent = intent_for(topic)
    local = {
        **state,
        "message": Message(content=step.goal.clause),
        "intent": intent,
        "memory_ref": {},
    }
    result = query_knowledge(
        ctx, local, args, bool(ctx.db.info.get("offline_evaluation")), public_only=True
    )
    product = args["product_id"]
    if result.trace["degraded"]:
        return None, result
    if intent == "spec":
        for hit in result.evidence:
            ref = hit.get("reference")
            if (
                hit.get("visibility") == "public"
                and hit.get("product_id") == product
                and topic in result.spec_check["by_ref"].get(ref, [])
            ):
                item = hit["approved"][topic]
                return AnswerFact(
                    step.id, product, topic, str(item["value"]), item["unit"], ref
                ), result
    else:
        guide = select_guidance(intent, step.goal.clause, result.evidence, result.references)
        if guide:
            return AnswerFact(step.id, product, topic, guide.text, "", guide.reference), result
    return None, result


def blocked(step, results, condition):
    for parent in step.requires:
        if results[parent].status != "ok":
            return StepResult(step.id, step.tool, "dependency_failed", False, reason=parent)
    if step.guard:
        fact = results[step.guard].fact
        if not fact or fact.field != "stock" or fact.unit != "米":
            return StepResult(step.id, step.tool, "dependency_failed", False, reason=step.guard)
        if condition.test(Decimal(fact.value)) != step.goal.branch:
            return StepResult(step.id, step.tool, "condition_not_met", False, reason=step.guard)
    return None


def invoke_tool(ctx, state, step, args):
    if step.tool == "stock":
        row, ref = query_stock(ctx.db, state["batch"], args)
        fact = (
            AnswerFact(step.id, args["product_id"], "stock", row["available_quantity"], "米", ref)
            if row["status"] == "ok"
            else None
        )
        return row["status"], fact, {}, [row]
    if step.tool == "order":
        row, bindings = query_order(ctx.db, {**state, "order_bindings": ["stock"]}, args)
        fact = None
        if row["status"] == "ok" and state["frame"].progress:
            fact = AnswerFact(
                step.id,
                bindings["product_id"],
                "order",
                row["stage"],
                "",
                "order:" + args["order_id"],
            )
        return row["status"], fact, bindings, [row]
    fact, result = knowledge(ctx, state, step, args)
    return "ok" if fact else "no_evidence", fact, {}, result.evidence


def verified_frame(state, ctx, frame):
    text = state["message"].content
    if state.get("proposal"):
        return frame == grounded(
            text, state["proposal"], batch_policy(state["batch"]).get("intent_confidence", 0.8)
        )
    if state.get("memory_ref", {}).get("resume_task_id"):
        from app.services.conversation_memory import resume_frame

        return frame == resume_frame(ctx.db, state)
    parsed = parse_request(text)
    if parsed.reason and state.get("memory_ref", {}).get("intent") == "stock":
        parsed = parse_memory_request(
            text, state.get("memory_ref", {}).get("inherited", {})
        ) or parsed
    return frame == parsed


def execute(state, ctx):
    started = time.perf_counter()
    frame, plan = state["frame"], state["execution_plan"]
    db = ctx.db
    entities = subject_entities(frame)
    results = {}
    evidence = []
    rankings = {}
    meta = {**state["execution_meta"], "dependencies": [], "subjects": {}}
    calls = db.info.setdefault("evaluation_calls", []) if db.info.get("offline_evaluation") else []
    if (
        plan.status != "approved"
        or plan != compile_plan(frame)
        or not verified_frame(state, ctx, frame)
    ):
        raise ValueError("unapproved execution plan")
    # Respect stricter limits inherited from the connection.
    old, configured = db.execute(
        text(
            "SELECT current_setting('statement_timeout'), setting::int "
            "FROM pg_settings WHERE name='statement_timeout'"
        )
    ).one()
    set_timeout = text("SELECT set_config('statement_timeout',:limit,true)")
    for step in plan.steps:
        skip = blocked(step, results, frame.condition)
        if skip:
            results[step.id] = skip
            continue
        remaining = int((state["deadline"] - time.perf_counter()) * 1000) - SUMMARY_MS
        if remaining <= 0:
            results[step.id] = StepResult(step.id, step.tool, "timeout", False, reason="deadline")
            continue
        keys = {
            "order": ("order_id",),
            "stock": ("product_id", "color_code"),
            "knowledge": ("product_id",),
        }
        args = {k: entities[k] for k in keys[step.tool]}
        if step.goal.product:
            args["product_id"] = step.goal.product
        call = dict(
            step_id=step.id, tool=step.tool, arguments=args, topic=step.goal.topic, status="started"
        )
        begin = time.perf_counter()
        try:
            with db.begin_nested():
                cap = min(remaining, STATEMENT_MS)
                db.execute(set_timeout, {"limit": str(min(cap, configured or cap))})
                calls.append(call)
                status, fact, bindings, rows = invoke_tool(ctx, state, step, args)
                db.execute(set_timeout, {"limit": old})
        except DBAPIError as exc:
            if (
                exc.connection_invalidated
                or getattr(exc.orig, "sqlstate", None) != "57014"
                or not calls
                or calls[-1] is not call
            ):
                raise
            status, fact, bindings, rows = "timeout", None, {}, []
        if time.perf_counter() >= state["deadline"] - SUMMARY_MS / 1000:
            status, fact, bindings, rows = "timeout", None, {}, []
        if db.info.get("offline_evaluation") and step.tool == "knowledge" and status != "timeout":
            rankings[step.id] = db.info["evaluation_ranking"]
        if status == "ok":
            entities.update(bindings)
            if step.tool == "knowledge":
                meta["subjects"][fact.reference] = args
            elif step.tool == "stock":
                meta["dependencies"].append(
                    {"tool": "stock", **args, "reference": fact.reference, "quantity": fact.value}
                )
            elif step.tool == "order":
                meta["dependencies"].append(
                    {
                        "tool": "order",
                        **args,
                        **bindings,
                        "stage": rows[0]["stage"] if frame.progress else None,
                    }
                )
        call.update(status=status, ms=round((time.perf_counter() - begin) * 1000, 2))
        results[step.id] = StepResult(step.id, step.tool, status, True, fact)
        for row in rows:
            if row["kind"] == "knowledge" and fact and row.get("reference") == fact.reference:
                previous = next((e for e in evidence if e.get("reference") == fact.reference), None)
                if previous is not None:
                    previous["field_names"] = list(
                        dict.fromkeys(previous["field_names"] + row["field_names"])
                    )
                    continue
            evidence.append(row)
    if db.info.get("offline_evaluation"):
        db.info["step_rankings"] = rankings
        db.info["evaluation_degraded"] = any(r["degraded"] for r in rankings.values())
    refs = list(dict.fromkeys(r.fact.reference for r in results.values() if r.fact))
    observed = {c["step_id"]: c for c in calls if "step_id" in c}
    summary = {
        "step_results": [
            {
                **asdict(r),
                "arguments": observed.get(r.step_id, {}).get("arguments", {}),
                "ms": observed.get(r.step_id, {}).get("ms"),
            }
            for r in results.values()
        ],
        "results": [
            {
                k: v
                for k, v in e.items()
                if k
                in {
                    "kind",
                    "status",
                    "product_id",
                    "reference",
                    "title",
                    "available_quantity",
                    "updated_at",
                    "visibility",
                    "document_id",
                    "version",
                    "order_id",
                    "search_mode",
                    "rank",
                    "rrf_rank",
                    "rerank_score",
                    "score",
                }
            }
            for e in evidence
            if e["kind"] != "knowledge" or e.get("reference") in refs
        ],
    }
    if frame.other_product:
        entities.pop("product_id", None)
    return dict(
        execution_results=list(results.values()),
        execution_meta=meta,
        entities=entities,
        evidence=evidence,
        evidence_refs=refs,
        trace_events=append_trace(state, "execute", started, {}, summary),
    )


def render(results, plan):
    reason = plan.reason
    if reason == "handoff":
        return None
    if reason == "missing_color":
        return "请提供需要查询的色号。"
    if not results:
        return "需要客服进一步确认您的查询要求。"
    parts = []
    has_else = any(s.goal.branch is False for s in plan.steps)
    for step, result in zip(plan.steps, results, strict=True):
        fact = result.fact
        if fact:
            if fact.field == "stock":
                quantity = format(Decimal(fact.value), "f")
                if "." in quantity:
                    quantity = quantity.rstrip("0").rstrip(".")
                parts.append(f"当前可用库存为 {quantity} 米。")
            elif fact.field == "order":
                parts.append(f"订单当前进度为{fact.value}。")
            elif fact.field in LABELS:
                parts.append(
                    f"{fact.product_id} 的{LABELS[fact.field]}为{fact.value} {fact.unit}".rstrip()
                    + "。"
                )
            else:
                parts.append(fact.value)
        elif result.status == "condition_not_met":
            if not has_else:
                parts.append("未满足库存条件，未继续查询该项资料。")
        elif result.status == "dependency_failed" and step.guard and result.reason == step.guard:
            parts.append("暂时无法判断库存条件，未继续查询相关资料。")
        elif result.status not in ("ok", "dependency_failed"):
            parts.append(
                {
                    "stock": "库存未能完整核实。",
                    "order": "暂时无法核实订单信息。",
                    "knowledge": f"{step.goal.product}“{step.goal.clause}”所需资料未能完整核实。",
                }[result.tool]
            )
    return "".join(dict.fromkeys(parts))


def verified_reply(prediction, draft, references):
    """Allow presentation spaces only at the edges of a numeric measurement."""
    if not draft or set(prediction.evidence_refs) != set(references):
        return False

    def canonical(text):
        return re.sub(
            r"(?<=为) *(?=[0-9])|(?<=[0-9]) *(?=(?:克/平方米|厘米|米|%))",
            "", text,
        )

    expected = canonical(draft)
    return canonical(prediction.body) in (expected, "您好，" + expected, "您好！" + expected)


def compose(state, ctx):
    start = time.perf_counter()
    draft = render(state.get("execution_results", []), state["execution_plan"])
    calls = list(state.get("llm_calls", []))
    batch = state["batch"]
    policy = batch_policy(batch)
    # Only expose the verified fact, never the full tool response.
    facts = [
        {
            "kind": r.tool,
            "status": r.status,
            "product_id": r.fact.product_id,
            "reference": r.fact.reference,
            "body": f"{r.fact.field}：{r.fact.value}{r.fact.unit}",
        }
        for r in state.get("execution_results", []) if r.status == "ok" and r.fact
    ]
    settings = ctx.settings_for(batch.id, policy)
    budget = state.get("live_budget_remaining")
    if (
        draft
        and facts
        and not ctx.force_mock
        and settings.ai_mode == "live"
        and policy.get("generation_enabled", True)
        and budget
        and not state.get("live_budget_block_reason")
        and start < state["deadline"]
    ):
        call = deepseek.compose(
            text="请按给定句子逐句回复，可加您好，不得省略或更改任何事实。" + draft,
            intent=state["intent"],
            route="review",
            evidence=facts,
            evidence_refs=state["evidence_refs"],
            settings=settings,
            deadline=state["deadline"],
            budget_remaining=max(Decimal(0), budget - reserved_by(calls)),
            retry=False,
        )
        if isinstance(call.value, deepseek.ReplyPrediction):
            if verified_reply(call.value, draft, state["evidence_refs"]):
                draft = call.value.body
            else:
                call.status, call.error_code = "rejected", "UNVERIFIED_FACTS"
        if ctx.db.info.get("eval_prepaid") and isinstance(call.value, deepseek.ReplyPrediction):
            sources = {}
            for fact in facts:
                ref = fact["reference"]
                sources[ref] = sources.get(ref, "") + fact["body"] + "。"
            ctx.db.info["eval_raw"] = {
                "body": call.value.body,
                "refs": call.value.evidence_refs,
                "accepted": call.status == "succeeded",
                "sources": sources,
            }
        calls.extend(call.attempts())
    return dict(
        reply_draft=draft,
        llm_calls=calls,
        trace_events=append_trace(
            state,
            "compose",
            start,
            {},
            {
                "draft_evidence_refs": state["evidence_refs"],
                "route": state["route"],
                "draft_created": bool(draft),
                "model_call": calls[-1] if calls and calls[-1]["stage"] == "compose" else None,
            },
        ),
    )


def attach_execution(graph, ctx):
    graph.add_node("compile", lambda state: prepare(state, ctx))
    graph.add_node("execute", lambda state: execute(state, ctx))
    graph.add_node("compose_execution", lambda state: compose(state, ctx))
    graph.add_conditional_edges(
        "compile",
        lambda s: "execute" if s["execution_plan"].status == "approved" else "compose_execution",
    )
    graph.add_edge("execute", "compose_execution")
    graph.add_edge("compose_execution", END)
