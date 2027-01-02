"""Conservative full-clause compiler. Model output cannot construct executable steps."""

import operator
import re
from dataclasses import dataclass, replace
from decimal import Decimal

from app.agent.entities import HANDOFF_TERMS, consultation_topic
from app.services.specifications import LABELS

OPS = {
    "超过": "gt",
    "多于": "gt",
    "高于": "gt",
    "不少于": "ge",
    "大于": "gt",
    "达到": "ge",
    "至少": "ge",
    "不足": "lt",
    "小于": "lt",
    "不超过": "le",
    "等于": "eq",
}
COMPARE = {
    "gt": operator.gt,
    "ge": operator.ge,
    "lt": operator.lt,
    "le": operator.le,
    "eq": operator.eq,
}
FIELDS = {v: k for k, v in LABELS.items()}
GUIDES = {
    "wash_dimensions": r"洗后尺寸(?:复核)?(?:需要|要|怎么|如何)?记录(?:什么|哪些内容)?",
    "report_reference": r"(?:引用检测报告|检测报告引用)(?:要|需|需要)?(?:列|写|展示)什么",
    "print": r"印花套色偏差(?:怎么|如何)核对",
}
SUBJECT = re.compile(r"(JX-\d{3})(?:[，, ]*(?:色号)?(\d{2}-\d{4}))?[，,]?(.*)", re.I | re.ASCII)
ORDER = re.compile(r"(?:查)?订单(TX-\d{8}-\d{3})(?:对应(?:的|面料的)?|的料|用的布|的)[，,]?(.*)", re.I | re.ASCII)
ORDER_STOCK = re.compile(
    r"(?:订单)?(TX-\d{8}-\d{3})(?:这张单)?(?:对应的那款料|对应的面料|用的布|对应的布)"
    r"[，,]?(?:麻烦|帮我)?(?:看看|查下|查一下)?(?:对应|还有多少|有多少)?库存(?:呀|呢|还有多少)?", re.I | re.ASCII
)
NUMBER = r"[0-9]{1,9}(?:\.[0-9]{1,2})?"
GATE = re.compile(
    r"(?:如果)?(?:库存|现货)(?:得)?(" + "|".join(OPS) + rf")({NUMBER})米(?:的话)?[，,]?"
    r"(?:才|再|就)?(?:麻烦|帮我|帮忙)?(?:查一下|查下|看下|查|告诉我|列一下|说下|说|报|我想看)(.+)"
)


@dataclass(frozen=True)
class Condition:
    op: str
    meters: Decimal

    def test(self, quantity: Decimal) -> bool:
        return COMPARE[self.op](quantity, self.meters)


@dataclass(frozen=True)
class Goal:
    topic: str
    clause: str
    branch: bool | None = None
    product: str = ""


@dataclass(frozen=True)
class RequestFrame:
    product: str = ""
    color: str = ""
    order: str = ""
    goals: tuple[Goal, ...] = ()
    condition: Condition | None = None
    reason: str = ""
    progress: bool = False
    schema_version: int = 2
    other_product: str = ""
    corrected: bool = False


@dataclass(frozen=True)
class Step:
    id: str
    tool: str
    goal: Goal
    requires: tuple[str, ...]
    guard: str | None = None


@dataclass(frozen=True)
class ExecutionPlan:
    status: str
    steps: tuple[Step, ...] = ()
    reason: str = ""
    schema_version: int = 2


def knowledge_goal(text, branch=None):
    if re.fullmatch(r"洗后尺寸复核(?:要)?(?:记|记录)哪些(?:数据|内容)", text):
        text = "洗后尺寸复核需要记录什么"
    if text in FIELDS:
        return Goal(FIELDS[text], text, branch)
    topic = consultation_topic(text)
    if topic in GUIDES and re.fullmatch(GUIDES[topic], text):
        return Goal(topic, text, branch)
    return None


def parse_request(text: str) -> RequestFrame:
    if any(term in text for term in HANDOFF_TERMS):
        return RequestFrame(reason="handoff")
    # Keep numeric token boundaries: "8 60" must never turn into 860.
    text = re.sub(r"\s+", " ", text.strip().rstrip("。？?"))
    text = re.sub(r"(?<![0-9]) | (?![0-9])", "", text)
    pair = re.fullmatch(
        r"(?:麻烦|请)?(?:把|比较|对比)?(JX-[0-9]{3})(?:和|与|跟|、)(JX-[0-9]{3})"
        r"(?:的|这两款)?[，,]?(克重|成分|门幅|一平米各有多重|每平方米各多少克)(?:对比|有什么区别|放一起比一下)?",
        text,
        re.I,
    )
    if pair and pair[1].upper() != pair[2].upper():
        products = (pair[1].upper(), pair[2].upper())
        field = pair[3] if pair[3] in FIELDS else "克重"
        goals = tuple(Goal(FIELDS[field], field, product=p) for p in products)
        return RequestFrame(product=products[0], other_product=products[1], goals=goals)
    correction = re.fullmatch(
        r"(?:(?:不是JX-[0-9]{3}[，,]?是)|换成?|改成)(JX-[0-9]{3})[，,]?(只查(?:克重|成分|门幅))",
        text,
        re.I,
    )
    if correction:
        return replace(parse_request(correction[1] + correction[2]), corrected=True)
    order = product = color = ""
    if match := ORDER_STOCK.fullmatch(text):
        return RequestFrame(order=match[1].upper(), goals=(Goal("stock", "库存"),))
    if match := ORDER.fullmatch(text):
        order, text = match.groups()
        order = order.upper()
    elif match := re.fullmatch(
        r"只(?:报|查|看)(?:一下)?(JX-[0-9]{3})[，, ]*(?:色号)?([0-9]{2}-[0-9]{4})"
        r"的(克重|成分|门幅)(?:就行)?[，,]库存(?:不用|不必|无需)(?:帮忙)?查了?", text, re.I
    ):
        return RequestFrame(match[1].upper(), match[2], goals=(knowledge_goal(match[3]),))
    elif match := SUBJECT.fullmatch(text):
        product, color, text = match.groups()
        product, color = product.upper(), color or ""
    else:
        return RequestFrame(reason="unresolved_subject")
    stock = Goal("stock", "库存")
    fields = re.fullmatch(
        r"(?:请|帮我)?(?:查一下|查|查询)?(?:的)?((?:库存|成分|克重|门幅)(?:(?:和|与|、|[，,]再?查?)(?:库存|成分|克重|门幅)){1,3})",
        text,
    )
    if fields:
        names = re.findall(r"库存|成分|克重|门幅", fields[1])
        tasks = tuple(
            stock if name == "库存" else knowledge_goal(name) for name in dict.fromkeys(names)
        )
        return RequestFrame(product, color, order, tasks)
    goals = []
    condition = None
    progress = False
    if text in ("库存", "查库存", "库存和当前进度都查一下"):
        progress = "进度" in text
        if progress and not order:
            return RequestFrame(reason="missing_order")
        goals.append(stock)
    elif match := re.fullmatch(
        r"(?:(?:不要查库存|库存(?:这次)?(?:先)?(?:别|不用)(?:查|看)了?)[，,])?(?:我)?只(?:查|看|想知道)(.+)", text
    ):
        goals.append(knowledge_goal(match[1]))
    elif match := re.fullmatch(r"库存(?:帮我)?(?:看看|查一下)[，,](克重|成分|门幅)也单独报一下(?:[，,]两件事互不影响)?", text):
        goals.extend([stock, knowledge_goal(match[1])])
    elif match := re.fullmatch(r"查库存[，,]另外独立查(?:一下)?(.+)", text):
        goals.extend([stock, knowledge_goal(match[1])])
    else:
        prefix = re.match(r"(?:查下|查)?库存和(成分|克重|门幅)[。；;]", text)
        goals.append(stock)
        if prefix:
            goals.append(knowledge_goal(prefix[1]))
            text = text[prefix.end() :]
            if re.match(r"(?:超过|达到|高于|少于|不足)", text):
                text = "库存" + text
        text = re.sub(rf"^有({NUMBER})米或更多", r"库存达到\1米", text)
        gate = GATE.fullmatch(text)
        if not gate:
            return RequestFrame(reason="unresolved_clause")
        condition = Condition(OPS[gate[1]], Decimal(gate[2]))
        branches = re.split(r"[，,]?(?:否则|不然|不够)就?(?:查|告诉我|说|报)", gate[3])
        if len(branches) > 2:
            return RequestFrame(reason="nested_condition")
        goals.extend(knowledge_goal(fragment, i == 0) for i, fragment in enumerate(branches))
    if None in goals:
        return RequestFrame(reason="unsupported_topic")
    return RequestFrame(product, color, order, tuple(goals), condition, progress=progress)


def parse_memory_request(text: str, inherited: dict[str, str]) -> RequestFrame | None:
    """Compile an explicit stock-color correction against a validated prior product."""
    product = inherited.get("product_id", "")
    if not re.fullmatch(r"JX-[0-9]{3}", product, re.I):
        return None
    text = re.sub(r"\s+", "", text.strip().rstrip("。？?！!"))
    color = re.fullmatch(
        r"(?:换成?|改成)([0-9]{2}-[0-9]{4})(?:还有货吗|有货吗|还有多少(?:库存)?|库存呢?)?"
        r"|不对[,，]?是([0-9]{2}-[0-9]{4})",
        text,
    )
    if not color:
        return None
    return RequestFrame(
        product=product.upper(),
        color=color[1] or color[2],
        goals=(Goal("stock", "库存"),),
        corrected=True,
    )


def compile_plan(frame: RequestFrame) -> ExecutionPlan:
    if frame.reason or not frame.goals:
        return ExecutionPlan("empty", reason=frame.reason or "empty")
    if frame.other_product:
        if (
            frame.order
            or frame.condition
            or frame.product == frame.other_product
            or tuple(g.product for g in frame.goals) != (frame.product, frame.other_product)
            or any(g.topic not in LABELS for g in frame.goals)
        ):
            return ExecutionPlan("rejected", reason="invalid_subjects")
    elif any(g.product for g in frame.goals):
        return ExecutionPlan("rejected", reason="invalid_subjects")
    if (frame.order and (frame.product or frame.color)) or (frame.progress and not frame.order):
        return ExecutionPlan("rejected", reason="conflicting_subject")
    if len(frame.goals) + int(frame.progress) > 4 or not (frame.order or frame.product):
        return ExecutionPlan("rejected", reason="invalid_request")
    if not frame.order and not frame.color and any(g.topic == "stock" for g in frame.goals):
        return ExecutionPlan("empty", reason="missing_color")
    steps = []
    bindings = ()
    if frame.order:
        steps.append(Step("s1", "order", Goal("order", "订单"), ()))
        bindings = ("s1",)
    stock_id = None
    for goal in frame.goals:
        sid = f"s{len(steps) + 1}"
        if goal.topic == "stock":
            if stock_id or goal.branch is not None:
                return ExecutionPlan("rejected", reason="invalid_stock")
            stock_id = sid
            steps.append(Step(sid, "stock", goal, bindings))
        else:
            guarded = goal.branch is not None
            if (guarded and not (stock_id and frame.condition)) or knowledge_goal(
                goal.clause, goal.branch
            ) != replace(goal, product=""):
                return ExecutionPlan("rejected", reason="invalid_goal")
            steps.append(
                Step(
                    sid,
                    "knowledge",
                    goal,
                    bindings + ((stock_id,) if guarded else ()),
                    stock_id if guarded else None,
                )
            )
    if frame.condition:
        value = frame.condition.meters
        if (
            frame.condition.op not in COMPARE
            or not value.is_finite()
            or not 0 <= value < 10**9
            or value.as_tuple().exponent < -2
            or not any(g.branch is True for g in frame.goals)
        ):
            return ExecutionPlan("rejected", reason="invalid_condition")
    # Only backward references to already constructed nodes are possible.
    return ExecutionPlan("approved", tuple(steps))
