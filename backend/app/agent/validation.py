import re

from app.agent.state import WorkflowState
from app.services import service_guidance, specifications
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


def customer_body(prediction, state):
    """Remove only standalone source annotations tied to a cited public passage."""
    body = prediction.body
    for item in state["evidence"]:
        ref = item.get("reference")
        if (item.get("kind") != "knowledge" or item.get("status") != "ok"
                or item.get("visibility") != "public" or ref not in prediction.evidence_refs
                or ref not in state["evidence_refs"] or not re.fullmatch(r"K\d+@\d+", ref)):
            continue
        body = re.sub(r"[（(](?:参考|参见)?" + re.escape(ref) + r"[）)]", "", body)
    return body.strip()


def _without_reported_dimensions(text, question):
    # A customer measurement can only be repeated with attribution and the
    # same direction and unit. It never authorizes another quantity.
    digits = str.maketrans("一二两三四五六七八九", "1223456789")
    pattern = r"(短|长|缩短|变长)了?(\d+(?:\.\d+)?|[一二两三四五六七八九])(厘米|毫米)"
    reported = set(re.findall(pattern, question.translate(digits)))
    def replace(match):
        return "客户描述的尺寸" if match.groups() in reported else match.group()
    return re.sub(r"(?:您提到|您描述|您反馈)(?:的)?(?:洗后)?" + pattern, replace, text)


def reply_validation_error(
    prediction: ReplyPrediction, state: WorkflowState, fallback: str, guidance=None
) -> str | None:
    if not set(prediction.evidence_refs).issubset(state["evidence_refs"]):
        return "UNKNOWN_EVIDENCE_REFERENCE"
    if state["evidence_refs"] and not prediction.evidence_refs:
        return "EVIDENCE_REFERENCE_REQUIRED"
    body = prediction.body
    if not body.strip() or re.search(r"K\d+@\d+", body, re.I):
        return "INVALID_CUSTOMER_BODY"
    if state["intent"] == "after_sales":
        if re.search(r"(?:已同意|同意|批准|决定|已确认|将为您)(?:全额|直接)?(?:赔付|赔偿|退款)", body):
            return "UNSUPPORTED_ACTION_OR_PROMISE"
        if re.search(r"[￥¥]\s*\d|[\d零一二两三四五六七八九十百千万亿]\s*(?:元|块钱|人民币)", body):
            return "UNSUPPORTED_NUMERIC_CLAIM"
    promise_text = re.sub(
        r"(^|[，。；、：！\s]|我们|目前|暂时|也)(?:无法|不能|不予|不作|暂不|不)(?:保证|承诺|确保)",
        r"\1", body,
    )
    if any(
        term in promise_text
        for term in (
            "已建工单",
            "已提交",
            "已经创建",
            "已经建单",
            "已经提交",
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
    if (state["intent"] in service_guidance.REVIEW_INTENTS
            and not service_guidance.informational_only(state, guidance)
            and not any(word in body for word in
                        ("核实", "复核", "人工确认", "人工处理", "客服确认", "人工核对"))):
        return "HUMAN_REVIEW_NOTICE_REQUIRED"
    # Numeric checks reduce accidental hallucination, they are not a proof of
    # factual correctness. Cloud drafts still require human confirmation in V1.
    source = fallback + " " + " ".join(
        str(item.get("body", "") if item.get("kind") == "knowledge" else item)
        for item in state["evidence"]
        if item.get("status") == "ok" and item.get("visibility") != "internal"
        and (item.get("kind") != "knowledge" or item.get("reference") in prediction.evidence_refs)
    )
    code = re.compile(r"(?<![a-z0-9-])(?:JX-?\d{3}|TX-\d{8}-\d{3})(?![a-z0-9-])", re.I)
    question = getattr(state.get("message"), "content", "")
    identifiers = {v.upper() for v in code.findall(question + " " + source)}
    product = state.get("entities", {}).get("product_id")
    if product and state["intent"] == "spec" and any(
        e.get("product_id") == product and e.get("approved") and e.get("status") == "ok"
        and e.get("visibility") == "public" and e.get("reference") in prediction.evidence_refs
        for e in state["evidence"]
    ):
        identifiers.add(product)
    if any(v.upper() not in identifiers for v in code.findall(prediction.body)):
        return "UNSUPPORTED_NUMERIC_CLAIM"
    allowed_numbers = set(re.findall(r"\d+(?:\.\d+)?", code.sub("", source)))
    numbers_text = code.sub("", body)
    if state["intent"] == "quality":
        numbers_text = _without_reported_dimensions(numbers_text, question)
    if not set(re.findall(r"\d+(?:\.\d+)?", numbers_text)).issubset(allowed_numbers):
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
    if state.get("spec_check", {}).get("reason") in {"PARTIAL_SUPPORT", "CONFLICT", "NO_EVIDENCE"}:
        return "INCOMPLETE_SPEC_EVIDENCE"
    return None
