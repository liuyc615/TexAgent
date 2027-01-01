"""Build review-only checklists from published public knowledge returned this turn."""
from dataclasses import dataclass
import re

from app.agent.entities import consultation_topic, product_ids


# Only render approved phrases attested by a single public passage.
TOPICS = {
    "environmental_claim": ("环保声明", ("证据", "成分", "工艺"),
                            "缺少可核验证据时不能宣传低碳或环保，只能描述已确认的成分或工艺。"),
    "wash_dimensions": ("洗后尺寸", ("经向", "纬向", "洗涤程序", "测试次数"),
                        "洗后尺寸复核请记录经向、纬向基准点、洗涤程序和测试次数。"),
    "elastic": ("弹力恢复", ("即时回弹", "残余伸长", "拉伸方向", "保持时间", "释放时间"),
                "请区分即时回弹与静置后的残余伸长，并记录拉伸方向、保持时间和释放时间。"),
    "air": ("透气测试", ("正反面", "孔径分布", "测试面积"),
            "透气测试前请确认正反面、孔径分布和测试面积。"),
    "handfeel": ("棉麻手感", ("同一光线", "整理状态"),
                 "棉麻手感比样请使用同一光线和相同的整理状态。"),
    "print": ("印花套色", ("确认稿", "颜色", "位置", "边缘", "花距"),
              "仅凭局部照片无法判断整幅。请对照确认稿检查颜色、位置、边缘和花距。"),
    "sample_scope": ("确认样", ("外观", "手感", "检测报告"),
                     "确认样只代表标注范围内的外观和手感，不能代替对应的检测报告。"),
    "report_reference": ("引用检测报告", ("编号", "版本", "签发日期", "适用样品"),
                         "引用检测报告应展示编号、版本、签发日期和适用样品，不能推导未检测项目的结论。"),
    "comparison": ("确认型号", ("成分", "克重", "弹性"),
                   "这些型号的成分、克重和弹性不同，不能直接通用，请先确认型号。"),
}


_INSTRUCTIONS = {
    "environmental_claim": r"再生、低碳或环保表述必须对应可核验的原料与检测资料。缺少证据时只能描述已确认的成分或工艺，不得自行推导环境结论",
    "wash_dimensions": r"洗后尺寸复核(?:按确认版洗标执行，)?记录经向、纬向基准点、洗涤程序和测试次数",
    "elastic": r"弹力恢复要区分即时回弹和静置后的残余伸长，记录拉伸方向、保持时间和释放时间",
    "air": r"透气测试前确认正反面、孔径分布和测试面积(?:，印花或复合区域需单独标记)?",
    "handfeel": r"棉麻手感受纱线批次、含湿状态和整理工艺影响，比样需使用同一光线和整理状态",
    "print": r"印花套色偏差要对照确认稿检查颜色、位置、边缘和花距，不能只凭局部照片判断整幅",
    "sample_scope": r"确认样只代表标注范围内的外观和手感，克重、色牢度、缩水仍需引用对应检测报告",
    "report_reference": r"引用检测报告应展示编号、版本、签发日期和适用样品，不能把已检测项目扩展解释为未检测项目",
    "comparison": r"JX-[0-9]{3}与JX-[0-9]{3}均属于汗布，但成分、克重和弹性不同，必须先确认型号再回答参数",
}


def topic_terms(text):
    topic = consultation_topic(text)
    if topic not in TOPICS:
        return ""
    anchor, fields, _ = TOPICS[topic]
    return " ".join(word for word in (anchor, *fields) if word not in text)


@dataclass(frozen=True)
class Guidance:
    text: str
    reference: str
    fields: tuple[str, ...]
    known: tuple[str, ...] = ()


PHOTO_ADVICE = "建议拍面料整体照片、问题部位近照和清晰的样布标签，方便定位。"


def asks_for_photos(question):
    return bool(re.search(r"拍(?:些|摄|哪几|点)?(?:什么|哪些|哪种|哪里|哪几|哪儿|几张)|怎么拍|哪些照片|照片.{0,4}怎么", question))


def photo_details(body):
    return (any(w in body for w in ("整体", "全景", "整幅", "全貌", "全图"))
            and any(w in body for w in ("近照", "近景", "特写", "细节图", "局部照片")))


def tailor_guidance(guidance, state, order):
    """Only remove a checklist request when its identifier is unambiguous."""
    fields = guidance.fields
    text = guidance.text
    question = state["message"].content
    entities = state.get("entities", {})
    known = []
    product = entities.get("product_id")
    if (product and re.fullmatch(r"JX-\d{3}", product)
            and product_ids(question) in ((), (product,))):
        known.extend(f for f in fields if f in {"面料型号", "型号"})
    if (order and order.get("status") == "ok" and "订单号" in fields and order.get("order_id")
            and order["order_id"] == entities.get("order_id")):
        known.append("订单号")
    if known:
        pending = tuple(f for f in fields if f not in known)
        if "订单号" in known:
            text = text.replace("请确认订单号和检测项目", "请确认检测项目")
        text = text.replace("请提供" + "、".join(fields), "请提供" + "、".join(pending))
        if "订单号" not in known:
            text = f"关于{product}，" + text
        fields = pending
    if state["intent"] == "after_sales" and asks_for_photos(question) and "样布标签" in fields:
        text = (PHOTO_ADVICE
                + text.replace("请提供" + "、".join(fields) + "。",
                               "请再补充" + "、".join(f for f in fields if f not in {"照片", "现场照片", "样布标签"}) + "。"))
    return Guidance(text, guidance.reference, fields, tuple(known))


def repeated_request(body, guidance):
    if not guidance or not guidance.known:
        return False
    field = "订单号" if "订单号" in guidance.known else "型号"
    return bool(re.search(r"(?:请|需|麻烦)(?:您)?(?:再|重新)?(?:提供|确认|告知|补充|发送)[^。！？；，]{0,32}" + field, body))


def refine_body(body, state, guidance):
    """Apply narrow customer-facing edits before all validation checks."""
    if state["intent"] == "after_sales" and guidance:
        question = state["message"].content
        amounts = re.findall(r"(?<![\d.,，])(\d+(?:\.\d{1,2})?)\s*元", question)
        if len(amounts) == 1 and re.search(r"赔|退款|退费", question):
            # Never authorize a customer-supplied amount as an enterprise fact.
            revised = re.sub(
                r"(^|[，。；])((?:目前|暂时|暂)?(?:无法|不能)确认)\s*"
                + re.escape(amounts[0]) + r"\s*元(?=[。；，]|$)",
                r"\1\2您提出的金额", body, count=1)
            if revised != body and len(revised) <= 2000:
                return revised, "amount"
    if state["intent"] == "quality":
        revised = body.replace("建议先请客户提供", "请您提供").replace("请补充客户描述的洗涤条件", "请补充洗涤条件")
        if revised != body:
            return revised, "customer_voice"
    if not guidance:
        return body, None
    if repeated_request(body, guidance):
        field = "订单号" if "订单号" in guidance.known else "(?:面料)?型号"
        rest = "|".join(re.escape(f) for f in guidance.fields)
        revised = re.sub(r"((?:^|[。，；])请(?:您)?(?:提供|确认))" + field
                         + r"[、和及](?=" + rest + ")", r"\1", body)
        if revised != body:
            return revised, "known_field"
    if (state["intent"] == "after_sales" and asks_for_photos(state["message"].content)
            and "照片" in body and "样布标签" in body and not photo_details(body)
            and not re.search(r"不必|不用|无需|不要|禁止|不能拍|只需|仅需", body)
            and len(body) + len(PHOTO_ADVICE) <= 2000):
        # Keep the greeting and the original qualification about returns.
        revised = re.sub(r"(?<=[、，])照片[、和及]样布标签", "面料整体照片、问题部位近照和清晰的样布标签",
                         body, count=1)
        if revised == body:
            revised = body.rstrip("。") + "。" + PHOTO_ADVICE
        if len(revised) <= 2000:
            return revised, "photo"
    return body, None


def informational_only(state, guidance):
    """Only published, single-topic instructions can omit the review notice."""
    if not guidance or state.get("additional_intents") or state["intent"] not in {"quality", "cert"}:
        return False
    text = state["message"].content
    topic = consultation_topic(text)
    return (topic in TOPICS and topic not in {"comparison", "environmental_claim"}
            and not re.search(r"投诉|赔|负责|责任|合格|达标|超标|退货|退款|订单|交期|这批|这单|判责|保证|承诺|申请|能用吗|TX-", text, re.I))


def color_review(state):
    if state["intent"] != "quality":
        return False
    text = state["message"].content
    return not consultation_topic(text) and any(
        word in text for word in ("色差", "色偏", "偏紫", "颜色", "染错", "样卡", "留样")
    )


def draft_requirements(state, guidance):
    rules = ["直接对客户称“您”，不用内部客服指令。结论只说一次，不套用“下一步”，不索取已知信息。"]
    if state["intent"] == "spec":
        rules.append("直接给出所问参数及单位，成分和比例沿用证据原文。无缺项时不追加问题。")
    elif state["intent"] == "delivery":
        rules.append("预计日期不等于确认交期。不得保证送达。交期未确认时须说明需人工确认，涉及具体到货承诺时说明需生产计划复核。")
    elif informational_only(state, guidance):
        rules.append("只解释所问知识或操作要点，不主动索取材料，不重复总结。")
    elif state["intent"] == "after_sales":
        rules.append("先回应诉求，再一次列出缺少的资料。赔付或退款仅称“您提出的金额”，不复述或确认金额。")
    elif state["intent"] == "cert":
        rules.append("按认证范围或报告申请分别回答，核实提示只说一次。")
    if guidance:
        rules.append("主依据为" + guidance.reference + "，必须引用并覆盖清单，勿混入相近业务流程。"
                     + guidance.text.removesuffix("具体情况请由人工核实。"))
        if guidance.known:
            rules.append("以下字段已知，不得再次询问：" + "、".join(guidance.known) + "。")
    if state["intent"] == "quality" and not guidance and any(w in state["message"].content for w in ("缩水", "洗后", "水洗")):
        rules.append("询问洗涤条件和测试前后尺寸供质检复核，不要求客户自行提供检测报告。")
    if color_review(state):
        rules.append("请您提供同一光源下的对比图和样布标签，以便核对确认样并复核。勿引入无关的印花套色或色点流程。")
    if state["intent"] == "after_sales" and "工单" in state["message"].content:
        rules.append("说明客服核实后可整理工单草稿，不能声称已建单。")
    if not informational_only(state, guidance) and state["intent"] in REVIEW_INTENTS:
        rules.append("必须说明需要人工核实。")
    return "".join(rules)


REVIEW_INTENTS = {"quality", "cert", "after_sales", "order", "delivery", "other"}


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
    if topic in TOPICS:
        _, fields, reply = TOPICS[topic]
        if not re.fullmatch(_INSTRUCTIONS[topic] + "。?", body):
            return None
        if topic == "comparison" and (
            "弹性不同" not in body or set(product_ids(body)) != set(product_ids(question))
        ):
            return None
        return reply + "具体情况请由人工核实。", fields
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
    topic = consultation_topic(question)
    if intent not in {"cert", "after_sales"} and not (
        intent == "quality" and topic in TOPICS or intent == "spec" and topic == "comparison"
    ):
        return None
    if topic not in TOPICS or intent == "after_sales":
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
