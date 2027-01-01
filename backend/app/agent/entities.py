import re

STOCK_TERMS = (
    "库存",
    "现货",
    "可用量",
    "还有多少",
    "还有货",
    "还有吗",
    "有货吗",
    "有货没有",
    "有多少",
    "几米",
    "有没有货",
    "余量",
    "剩多少",
    "可供数量",
    "inventory",
    "in stock",
    "available stock",
)
QUALITY_TERMS = (
    "质量",
    "色差",
    "色偏",
    "颜色不一致",
    "颜色对不上",
    "颜色有偏差",
    "瑕疵",
    "投诉",
    "退货",
    "赔偿",
    "索赔",
    "破洞",
    "污渍",
    "缩水",
    "染错",
    "样卡",
    "留样",
    "不一样",
    "偏紫",
)
ORDER_TERMS = (
    "订单",
    "订单号",
    "那一单",
    "这一单",
    "发货",
    "出库",
    "打样",
    "投产",
    "交期",
    "什么时候到",
    "何时到",
    "生产进度",
    "生产情况",
    "进度",
)
DELIVERY_TERMS = ("预计日期", "哪天能交", "交付", "到货", "送到", "承诺", "保证", "确保", "之前送")
CERT_TERMS = ("认证", "证书", "检测报告", "检测项目", "欧盟", "出口", "低碳环保", "环保声明", "低碳宣传")
AFTER_SALES_TERMS = ("售后", "退全款", "换掉", "换货", "赔我", "售后工单")
HANDOFF_TERMS = ("转人工", "真人", "人工处理", "不要机器人", "非常不满意", "别再给我发")
SPEC_TERMS = (
    *(fiber + suffix for fiber in ("涤纶", "棉", "亚麻", "氨纶", "纤维")
      for suffix in ("含量", "的含量", "占比", "的占比", "占多少")),
    "布幅", "多宽", "平方重", "每平米", "一平方多重", "什么纤维", "占几成",
    "耐磨",
    "成分",
    "门幅",
    "幅宽",
    "克重",
    "每平方米",
    "比例",
    "各占",
    "规格",
    "参数",
    "材质",
    "哪款面料",
    "哪种面料",
    "什么面料",
    "面料是什么",
)
PRODUCT_ALIASES = {
    "纯棉精梳汗布": "JX-220",
    "棉氨弹力汗布": "JX-180",
    "涤棉斜纹布": "JX-310",
    "速干网眼布": "JX-145",
    "棉麻平纹布": "JX-260",
    "双面摇粒绒": "JX-400",
}


_WASH_SHRINKAGE = re.compile(
    r"洗(?:涤后|过后|完后?|后|了以后|了一次后?)[，, ]*"
    r"(?:这块布|面料|布料|尺寸|长度|宽度|门幅|衣长)?(?:明显|好像|有点|都)?"
    r"(?:变小|变短|变窄|缩短|缩小|短了|小了|窄了)"
)


def product_ids(text: str) -> tuple[str, ...]:
    codes = re.findall(r"(?<![a-z0-9-])JX-?\d{3}(?![a-z0-9-])", text, re.I)
    ids = ["JX-" + code[-3:] for code in codes]
    ids.extend(code for alias, code in PRODUCT_ALIASES.items() if alias in text)
    return tuple(dict.fromkeys(ids))


def consultation_topic(text: str) -> str | None:
    if any(w in text for w in ("低碳环保", "环保声明", "低碳宣传")) and any(
        w in text for w in ("宣传", "声明", "宣称", "表述", "证据")
    ):
        return "environmental_claim"
    if "检测报告" in text:
        if "确认样" in text and any(w in text for w in ("代替", "替代", "取代", "等同")):
            return "sample_scope"
        if any(w in text for w in ("引用", "未检测项目", "签发日期", "引述")):
            return "report_reference"
    if len(product_ids(text)) > 1:
        return "comparison"
    if any(w in text for w in ("投诉", "赔偿", "索赔", "退货", "负责", "超标")):
        return None
    if re.search(r"(洗后|水洗|洗涤后).{0,6}尺寸", text) and re.search(r"记录|复核|测试|测量", text):
        return "wash_dimensions"
    if re.search(r"弹力恢复|弹性恢复|即时回弹|残余伸长", text):
        return "elastic"
    if re.search(r"透气(?:性|率|性能)?(?:测试|检测|试验)|测试.{0,5}透气", text):
        return "air"
    if "手感" in text and re.search(r"棉麻|批次|比样|对样", text):
        return "handfeel"
    if re.search(r"套色|套印", text) and re.search(r"印花|偏差|错位|对照", text):
        return "print"
    return None


def is_quality_request(text: str) -> bool:
    topic = consultation_topic(text)
    if topic in {"sample_scope", "report_reference", "environmental_claim"}:
        return False
    if topic and topic != "comparison":
        return True
    return any(term in text for term in QUALITY_TERMS) or bool(_WASH_SHRINKAGE.search(text))


def needs_wash_review(text: str) -> bool:
    return any(term in text for term in ("缩水", "水洗", "洗后", "尺寸")) or bool(_WASH_SHRINKAGE.search(text))


def color_list_mode(text: str) -> str | None:
    """Only match a standalone request about one explicit product."""
    if len(product_ids(text)) != 1:
        return None
    clause = re.sub(r"\s+", "", text).strip("。！!？?")
    product = r"(?:JX-?\d{3}|" + "|".join(map(re.escape, PRODUCT_ALIASES)) + ")"
    prefix = rf"(?:请问|麻烦|请)?(?:帮我)?(?:查一下|查下|查询|看看|查查)?{product}(?:这款)?(?:面料)?的?"
    colors = r"(?:色号|颜色)"
    patterns = {
        "available": rf"(?:现在|目前)?(?:(?:都)?有?哪些{colors}(?:现在|目前)?(?:有现货|有库存|有货|可供货)"
                     rf"|有哪些(?:现货|有库存的|有现货的){colors}|(?:现货|库存)(?:都)?有哪些{colors})",
        "quantities": rf"(?:每个|各个|各){colors}的?(?:库存|现货)?(?:分别|各)?(?:还有|有|是)?(?:多少米|多少库存|多少|几米)",
        "recorded": rf"(?:(?:都)?有(?:哪些|什么|哪几种){colors}|{colors}(?:都)?有哪些|{colors}(?:列表|清单))",
    }
    for mode, pattern in patterns.items():
        if re.fullmatch(prefix + pattern + r"(?:呢|啊|吗)?", clause, re.I):
            return mode
    return None


def extract_entities(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    products = product_ids(text)
    color = re.search(r"(?<![A-Za-z0-9-])\d{2}-\d{4}(?![A-Za-z0-9-])", text)
    order = re.search(r"(?<![A-Za-z0-9-])TX-\d{8}-\d{3}(?![A-Za-z0-9-])", text, re.IGNORECASE)
    if len(products) == 1:
        found["product_id"] = products[0]
    if color:
        found["color_code"] = color.group(0)
    if order:
        found["order_id"] = order.group(0).upper()
    return found


def find_additional_intents(text: str, primary: str) -> list[str]:
    lowered = text.casefold()
    candidates = (
        ("stock", STOCK_TERMS),
        ("delivery", DELIVERY_TERMS),
        ("order", ORDER_TERMS),
        ("quality", QUALITY_TERMS),
        ("cert", CERT_TERMS),
        ("after_sales", AFTER_SALES_TERMS),
        ("spec", SPEC_TERMS),
    )
    return [
        intent
        for intent, terms in candidates
        if intent != primary and (
            is_quality_request(lowered) if intent == "quality" else any(term in lowered for term in terms)
        )
    ]


def missing_slots(intent: str, entities: dict[str, str]) -> list[str]:
    required = {
        "stock": ("product_id", "color_code"),
        "spec": ("product_id",),
        "order": ("order_id",),
    }.get(intent, ())
    return [slot for slot in required if not entities.get(slot)]
