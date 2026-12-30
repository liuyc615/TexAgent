import re

from app.agent.state import WorkflowState
from app.services import specifications
from app.services.deepseek import (
    AgentPlan,
    ReplyPrediction,
)


def validate_plan(
    value: AgentPlan, allowed_tools: list[str]
) -> tuple[list[dict[str, object]] | None, str | None]:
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


def reply_validation_error(
    prediction: ReplyPrediction, state: WorkflowState, fallback: str
) -> str | None:
    if not set(prediction.evidence_refs).issubset(state["evidence_refs"]):
        return "UNKNOWN_EVIDENCE_REFERENCE"
    if state["evidence_refs"] and not prediction.evidence_refs:
        return "EVIDENCE_REFERENCE_REQUIRED"
    if any(
        term in prediction.body
        for term in (
            "已发送",
            "已创建",
            "已建单",
            "已退款",
            "已分派",
            "已下单",
            "保证",
            "确保",
            "一定能",
            "包赔",
            "承诺",
        )
    ):
        return "UNSUPPORTED_ACTION_OR_PROMISE"
    if state["intent"] in {
        "quality",
        "cert",
        "after_sales",
        "order",
        "delivery",
        "other",
    } and not any(
        word in prediction.body for word in ("核实", "复核", "人工确认", "人工处理", "客服确认")
    ):
        return "HUMAN_REVIEW_NOTICE_REQUIRED"
    # Numeric checks reduce accidental hallucination, they are not a proof of
    # factual correctness. Cloud drafts still require human confirmation in V1.
    source = fallback + " ".join(
        str(item.get("body", "") if item.get("kind") == "knowledge" else item)
        for item in state["evidence"]
        if item.get("status") == "ok"
    )
    allowed_numbers = set(re.findall(r"\d+(?:\.\d+)?", source))
    if not set(re.findall(r"\d+(?:\.\d+)?", prediction.body)).issubset(allowed_numbers):
        return "UNSUPPORTED_NUMERIC_CLAIM"
    if state["intent"] == "spec" and not specifications.supported_claims(
        prediction.body,
        [
            e.get("approved", {})
            for e in state["evidence"]
            if e.get("reference") in prediction.evidence_refs
        ],
    ):
        return "UNSUPPORTED_SPEC_CLAIM"
    if state.get("spec_check", {}).get("reason") in {"PARTIAL_SUPPORT", "CONFLICT"}:
        return "INCOMPLETE_SPEC_EVIDENCE"
    return None
