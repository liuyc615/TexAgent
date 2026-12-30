import time

from app.agent.policy import batch_policy
from app.agent.runtime import WorkflowRuntime, reserved_by
from app.agent.state import WorkflowState
from app.agent.templates import rule_draft
from app.agent.trace import append_trace
from app.agent.validation import reply_validation_error
from app.services.deepseek import ReplyPrediction
from app.services.deepseek import compose as deepseek_compose


def compose(state: WorkflowState, *, ctx: WorkflowRuntime) -> dict:
    started = time.perf_counter()
    route_name = state["route"]
    if state["conversation"].owner_mode in {"human", "pending_takeover"}:
        return {
            "route": "handoff",
            "reply_draft": None,
            "trace_events": append_trace(
                state,
                "compose",
                started,
                {"route": route_name},
                {"draft_created": False, "model_skipped": "human_owned"},
            ),
        }
    if state["conversation"].owner_mode == "human_copilot":
        suggestions = {
            "quality": "建议客服核对订单、样布标签和对比照片，再决定是否创建质量复核工单。",
            "order": "建议客服核对订单归属和当前生产节点，再向客户确认进度。",
            "delivery": "建议客服请生产计划人员核对交期后回复客户。",
            "spec": "建议客服从已发布知识中确认规格后再回复客户。",
            "stock": "建议客服按需核对可用库存和更新时间，确认后再回复客户。",
        }
        reply = suggestions.get(
            state["intent"], "建议客服先确认客户诉求和可用业务资料，再回复客户。"
        )
        return {
            "route": "human_only",
            "reply_draft": reply,
            "trace_events": append_trace(
                state,
                "copilot_suggest",
                started,
                {"intent": state["intent"]},
                {"draft_created": True, "visibility": "internal_only", "auto_send": False},
            ),
        }
    reply, route_name, used_refs, reason, guidance = rule_draft(state)
    calls = list(state.get("llm_calls", []))
    llm = None
    policy = batch_policy(state["batch"])
    settings = ctx.settings_for(getattr(state["batch"], "id", None), policy)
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
        not ctx.force_mock
        and settings.ai_mode == "live"
        and policy.get("generation_enabled", True)
        and state.get("complexity") != "complex"
        and state["intent"] not in {"stock", "greeting"}
        and route_name not in {"clarify", "handoff", "human_only"}
    ):
        llm = deepseek_compose(
            deadline=state["deadline"],
            budget_remaining=(
                state.get("live_budget_remaining", settings.deepseek_message_budget_cny)
                - reserved_by(calls)
                if settings.deepseek_message_budget_cny is not None
                else None
            ),
            settings=settings,
            instructions=prompts.get("reply_instructions", ""),
            retry=policy.get("retry_enabled", True) and not any(c["attempt"] > 1 for c in calls),
            text=state["message"].content,
            intent=state["intent"],
            route=route_name,
            evidence=[item for item in state["evidence"] if item.get("visibility") != "internal"],
            evidence_refs=state["evidence_refs"],
        )
        if isinstance(llm.value, ReplyPrediction):
            prediction = llm.value
            if ctx.db.info.get("eval_prepaid") is True:
                from app.services.eval_scoring import capture
                ctx.db.info["eval_raw"] = capture(state, prediction)
            reason = reply_validation_error(prediction, state, reply)
            if not reason and state["intent"] in {"cert", "after_sales"}:
                knowledge_refs = {
                    item["reference"]
                    for item in state["evidence"]
                    if item["kind"] == "knowledge"
                    and item.get("reference") in prediction.evidence_refs
                }
                if guidance and (
                    knowledge_refs != {guidance.reference}
                    or not all(field in prediction.body for field in guidance.fields)
                ):
                    reason = "CHECKLIST_REFERENCE_MISMATCH"
                elif not guidance and knowledge_refs:
                    reason = "CHECKLIST_REFERENCE_MISMATCH"
            if ctx.db.info.get("eval_prepaid") is True:
                ctx.db.info["eval_raw"]["accepted"] = not reason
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
        "trace_events": append_trace(
            state,
            "compose",
            started,
            {"route": state["route"], "evidence_refs": state["evidence_refs"]},
            {
                "draft_created": True,
                "model_call": llm.metadata() if llm else None,
                "attempts": [
                    {
                        "attempt": c["attempt"],
                        "error_code": c["error_code"],
                        "duration_ms": c["duration_ms"],
                    }
                    for c in llm.attempts()
                ]
                if llm
                else [],
                "route": route_name,
                "reason_code": reason,
                "draft_evidence_refs": used_refs,
                **(
                    {"checklist_fields": list(guidance.fields)}
                    if guidance and reason != "MODEL_REVIEW"
                    else {}
                ),
            },
            status="degraded" if llm and llm.error_code else "succeeded",
            error_code=llm.error_code if llm else None,
        ),
    }
