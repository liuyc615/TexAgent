"""Build review-only checklists from published public knowledge returned this turn."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Guidance:
    text: str
    reference: str
    fields: tuple[str, ...]


def is_report(text: str) -> bool:
    return any(word in text for word in ("检测报告", "检测项目", "检验报告", "检测资料"))


def _fields(value, allowed, required):
    items = tuple(re.split(r"[、，,和及]", value))
    if required <= set(items) <= allowed and len(items) == len(set(items)):
        return items
    return ()


def _extract(topic, body, question):
    # Parse complete, affirmative instructions. Never interpolate arbitrary knowledge
    # text, quotations, exceptions, or promises into a customer-facing draft.
    body = re.sub(r"\s+", "", body)
    if topic == "report":
        match = re.fullmatch(r"核对订单(?:号)?和检测项目，由技术和质检人员核实报告(.+?)(?:。)?", body)
        if match:
            fields = _fields(match[1], {"版本", "有效期", "可提供范围", "适用范围"}, {"版本", "有效期"})
            if fields:
                return (f"请确认订单号和检测项目，技术和质检人员需核实报告{'、'.join(fields)}后再回复。",
                        ("订单号", "检测项目", *fields))
    elif topic == "cert":
        match = re.fullmatch(r"(?:认证按产品及用途逐项核对。)?(?:请)?提供(.+?)后交人工确认(?:。)?", body)
        if match:
            fields = _fields(match[1], {"面料型号", "型号", "目标市场", "认证名称", "用途", "产品用途"},
                             {"目标市场", "认证名称"})
            if fields and {"型号", "面料型号"}.intersection(fields):
                return (f"需按产品及用途重新核对认证范围。请提供{'、'.join(fields)}，由客服人工核实。", fields)
    elif topic == "after_sales":
        match = re.fullmatch(r"(?:记录|收集)(.+?)，交客服核实。退换货和赔付须另行确认(?:。)?", body)
        if match:
            fields = _fields(match[1], {"订单号", "问题描述", "照片", "样布标签", "批次号", "现场照片"},
                             {"问题描述", "样布标签"})
            if fields and {"照片", "现场照片"}.intersection(fields):
                reply = f"请提供{'、'.join(fields)}。售后申请需人工核实，退换货和赔付须另行确认。"
                if "工单" in question:
                    reply += "客服核实后可整理工单草稿。"
                return reply, fields
    return None


def make_guidance(topic, body, question, reference, visibility):
    if visibility != "public" or not reference or not isinstance(body, str):
        return None
    parsed = _extract(topic, body, question)
    if not parsed:
        return None
    text, fields = parsed
    return Guidance(text, reference, fields)


def select_guidance(intent, question, evidence, public_refs):
    if intent not in {"cert", "after_sales"}:
        return None
    topic = "report" if intent == "cert" and is_report(question) else intent
    if topic == "report" and any(w in question for w in ("认证", "证书")):
        return None
    selected = None
    for hit in evidence:
        if (hit.get("kind") != "knowledge" or hit.get("status") != "ok"
                or hit.get("visibility") != "public" or hit.get("degraded")
                or hit.get("reference") not in public_refs):
            continue
        parsed = make_guidance(topic, hit.get("body", ""), question, hit.get("reference"),
                               hit.get("visibility"))
        if parsed:
            if selected and set(parsed.fields) != set(selected.fields):
                return None
            if not selected:
                selected = parsed
    return selected
