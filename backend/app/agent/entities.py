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
CERT_TERMS = ("认证", "证书", "检测报告", "检测项目", "欧盟", "出口")
AFTER_SALES_TERMS = ("售后", "退全款", "换掉", "换货", "赔我", "售后工单")
HANDOFF_TERMS = ("转人工", "真人", "人工处理", "不要机器人", "非常不满意", "别再给我发")
SPEC_TERMS = (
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


def is_quality_request(text: str) -> bool:
    return any(term in text for term in QUALITY_TERMS) or bool(_WASH_SHRINKAGE.search(text))


def needs_wash_review(text: str) -> bool:
    return any(term in text for term in ("缩水", "水洗", "洗后", "尺寸")) or bool(_WASH_SHRINKAGE.search(text))


def extract_entities(text: str) -> dict[str, str]:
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
