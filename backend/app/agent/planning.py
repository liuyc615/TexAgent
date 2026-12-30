import re
import time

from app.agent.entities import (
    ORDER_TERMS,
    PRODUCT_ALIASES,
    SPEC_TERMS,
    missing_slots,
)
from app.agent.policy import batch_policy
from app.agent.runtime import WorkflowRuntime, reserved_by
from app.agent.state import WorkflowState
from app.agent.trace import append_trace
from app.agent.validation import validate_plan
from app.services.deepseek import AgentPlan
from app.services.deepseek import plan_tasks as deepseek_plan_tasks


def plan(state: WorkflowState, *, ctx: WorkflowRuntime) -> dict:
    started = time.perf_counter()
    batch = state["batch"]
    policy = batch_policy(batch)
    settings = ctx.settings_for(getattr(batch, "id", None), policy)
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
    elif any(
        i in intents and t not in bindings and missing_slots(i, state["entities"])
        for t, i in mapping.items()
    ):
        error = "PLAN_MISSING_FIELDS"
    elif "order" in intents and not state["conversation"].customer_id:
        error = "PLAN_ORDER_SCOPE"
    elif len(tools) < 2 or set(tools) - mapping.keys() or {mapping[t] for t in tools} != intents:
        error = "PLAN_UNSUPPORTED"
    elif calls and calls[-1]["status"] in {"fallback", "rejected"}:
        error = "PLAN_UNCERTAIN_INTENT"
    elif len(
        {pid for alias, pid in PRODUCT_ALIASES.items() if alias in text}
        | set(re.findall(r"JX-\d{3}", text.upper()))
    ) > 1 or any(
        len(set(re.findall(pattern, text.upper()))) > 1
        for pattern in (r"(?<![A-Z0-9-])\d{2}-\d{4}(?![A-Z0-9-])", r"TX-\d{8}-\d{3}")
    ):
        error = "PLAN_AMBIGUOUS_ENTITY"
    elif any(
        word in text
        for word in (
            "如果",
            "若",
            "超过",
            "达到",
            "否则",
            "才查",
            "至少",
            "以上",
            "大于",
            "低于",
            "小于",
            "不足",
            "够",
            "不满",
            "多于",
            "少于",
        )
    ):
        # Only apply a quantity condition to a single, clearly identified follow-up.
        match = re.search(
            r"(?<![无没])(?:库存|现货)\s*(达到|超过|至少)\s*"
            r"(\d{1,9}(?:\.\d{1,2})?)\s*米[，, ]*(?:再|才|就)",
            text,
        )
        if (
            match
            and not bindings
            and len(tools) == 2
            and "stock" in tools
            and "否则" not in text
            and any(
                w in text[match.end() :]
                for w in (SPEC_TERMS if "knowledge" in tools else ORDER_TERMS)
            )
            and len(re.findall(r"\d+\s*米", text)) == 1
        ):
            gate = {"operator": "gt" if match[1] == "超过" else "ge", "meters": match[2]}
        else:
            error = "PLAN_UNSUPPORTED_CONDITION"
    if not error:
        ordered = sorted(tools, key=lambda t: t != "stock") if gate else tools
        if bindings:
            ordered = sorted(tools, key=lambda t: t != "order")
        steps = [
            {
                "tool": t,
                "intent": mapping[t],
                "depends_on": [0] if (gate and i) or t in bindings else [],
            }
            for i, t in enumerate(ordered)
        ]
        if (
            not ctx.force_mock
            and settings.ai_mode == "live"
            and policy.get("planning_enabled", False)
        ):
            limit = state.get("live_budget_remaining", settings.deepseek_message_budget_cny)
            llm = deepseek_plan_tasks(
                text=text,
                intent=state["intent"],
                entities=state["entities"],
                allowed_tools=ordered,
                gate=gate,
                order_bindings=bindings,
                deadline=state["deadline"],
                settings=settings,
                budget_remaining=limit - reserved_by(calls) if limit is not None else None,
                retry=policy.get("retry_enabled", True)
                and not any(c["attempt"] > 1 for c in calls),
            )
            if isinstance(llm.value, AgentPlan):
                steps, error = validate_plan(llm.value, tools)
                if (
                    not error
                    and gate
                    and (steps[0]["tool"] != "stock" or steps[1]["depends_on"] != [0])
                ):
                    error = "PLAN_CONDITION_MISMATCH"
                if (
                    not error
                    and bindings
                    and (
                        steps[0]["tool"] != "order"
                        or any(0 not in s["depends_on"] for s in steps if s["tool"] in bindings)
                    )
                ):
                    error = "PLAN_DEPENDENCY_INVALID"
                if error:
                    llm.status, llm.error_code = "rejected", error
            else:
                error = llm.error_code or "PLAN_INVALID"
            calls.extend(llm.attempts())
    if error:
        steps = []
    return {
        "plan_steps": steps,
        "plan_error": error,
        "stock_gate": gate,
        "llm_calls": calls,
        "route": "review",
        "trace_events": append_trace(
            state,
            "plan",
            started,
            {"queries": tools},
            {
                "steps": steps,
                "source": "model" if llm else "rules",
                "condition": gate,
                "order_bindings": bindings,
                "reason_code": error,
                "model_call": llm.metadata() if llm else None,
                "attempts": [
                    {k: c[k] for k in ("attempt", "error_code", "duration_ms")}
                    for c in llm.attempts()
                ]
                if llm
                else [],
            },
            status="degraded" if error else "succeeded",
            error_code=error,
        ),
    }


def verify_plan(state: WorkflowState) -> dict:
    started = time.perf_counter()
    results = state["plan_results"]
    error = None
    if [r["tool"] for r in results] != [s["tool"] for s in state["plan_steps"]] or any(
        r["status"] not in {"ok", "condition_not_met"} for r in results
    ):
        error = "PLAN_INCOMPLETE"
    return {
        "plan_error": error,
        "route": "review",
        "trace_events": append_trace(
            state,
            "verify_plan",
            started,
            {},
            {"step_results": results, "reason_code": error},
            status="degraded" if error else "succeeded",
            error_code=error,
        ),
    }
