"""Specification evidence. Only explicitly reviewed, verbatim spans are eligible."""
import re

LABELS = {"composition": "成分", "weight_gsm": "克重", "width_cm": "门幅",
          "abrasion_cycles": "耐磨次数"}
TERMS = {"composition": ("成分", "材质", "各占", "比例", "什么面料", "哪种面料",
                         "什么纤维", "含量", "占比", "占多少", "占几成", "多少棉", "弹性纤维"),
         "weight_gsm": ("克重", "每平方米", "多少克", "每平米", "平方重", "一平方多重"),
         "width_cm": ("幅宽", "门幅", "布幅", "多宽", "公分宽"),
         "abrasion_cycles": ("耐磨", "摩擦次数")}
PATTERNS = {
    "composition": (r"(?:成分(?:为|是|[:：])?\s*)?(纯棉|全涤|\d+(?:\.\d+)?%\s*(?:涤纶|棉|氨纶|亚麻)(?:[、，, ]+\d+(?:\.\d+)?%\s*(?:涤纶|棉|氨纶|亚麻))*)", ""),
    "weight_gsm": (r"克重\s*[为是:：]?\s*(\d+(?:\.\d+)?)\s*克\s*/\s*平方米", "克/平方米"),
    "width_cm": (r"(?:门幅|幅宽)\s*[为是:：]?\s*(\d+(?:\.\d+)?)\s*厘米", "厘米"),
    "abrasion_cycles": (r"耐磨(?:次数)?\s*[为是:：]?\s*(\d+)\s*次", "次"),
}


def extract(text):
    out = {}
    for name, (pattern, unit) in PATTERNS.items():
        hits = list(re.finditer(pattern, text))
        if name == "composition":
            hits = [m for m in hits if m.end() == len(text) or text[m.end()] in "，。；、,; \n"]
        if not hits or len({m[1] for m in hits}) != 1:
            continue
        m = hits[0]
        value = m[1]
        if unit:
            value = float(value) if "." in value else int(value)
            if not 0 < value < 1_000_000_000:
                continue
        elif "%" in value and abs(sum(float(i) for i in re.findall(r"(\d+(?:\.\d+)?)%", value)) - 100) > 0.001:
            continue
        start = m.start() if unit else m.start(1)
        out[name] = {"value": value, "unit": unit, "span": [start, m.end()], "quote": text[start:m.end()]}
    return out


def requested(text):
    fields = [key for key, terms in TERMS.items() if any(term in text for term in terms)]
    return fields or ["composition", "weight_gsm", "width_cm"]


def supported(candidate):
    v = candidate.version
    if getattr(v, "trust_level", None) != "authoritative" or not v.product_id:
        return {}
    offset = candidate.chunk.start_char if candidate.chunk else 0
    result = {}
    for key, fact in (v.facts or {}).items():
        a, b = fact["span"]
        if offset <= a < b <= offset + len(candidate.text) and candidate.text[a-offset:b-offset] == fact["quote"]:
            result[key] = fact
    return result


def assess(found, product, text):
    needed = requested(text)
    choices = {}
    conflicts = set()
    for i, hit in enumerate(found.candidates):
        if hit.version.product_id != product:
            continue
        for key, fact in supported(hit).items():
            if key not in needed:
                continue
            if key in choices and choices[key][1]["value"] != fact["value"]:
                conflicts.add(key)
            elif i < found.top_k:
                choices.setdefault(key, (hit.ref, fact))
    missing = [k for k in needed if k not in choices and k not in conflicts]
    by_ref = {}
    parts = []
    for key in needed:
        if key in choices and key not in conflicts:
            ref, fact = choices[key]
            by_ref.setdefault(ref, []).append(key)
            parts.append(f"{LABELS[key]}为{fact['value']} {fact['unit']}".strip())
    if conflicts:
        parts.append("、".join(LABELS[k] for k in sorted(conflicts)) + "的资料存在冲突，需要客服核实")
    if missing:
        parts.append("、".join(LABELS[k] for k in missing) + "需要核实")
    reason = ("CONFLICT" if conflicts else "NO_EVIDENCE" if not choices else
              "PARTIAL_SUPPORT" if missing else None)
    return {"requested_fields": needed, "missing_fields": missing, "conflict_fields": sorted(conflicts),
            "reason": reason, "by_ref": by_ref, "reply": "，".join(parts) + "。"}


def legacy_ratios(text):
    return re.sub(r"(涤纶|棉|氨纶|亚麻)\s*占\s*(\d+(?:\.\d+)?)\s*[%％]", r"\2% \1", text)


FIBER = r"(?:涤纶|棉|氨纶|亚麻)"
PERCENT = r"(\d+(?:\.\d+)?)\s*[%％]"
FIBER_FIRST = re.compile(
    rf"({FIBER})\s*(?:的\s*)?(?:占比|比例|含量|占)\s*(?:为|是|[:：])?\s*{PERCENT}"
)
PERCENT_FIRST = re.compile(rf"(?<![\d.]){PERCENT}\s*({FIBER})(?!纶|麻|混纺)")


def normalize_ratios(text):
    return FIBER_FIRST.sub(r"\2% \1", text)


def composition_pairs(text):
    return {(fiber, float(number)) for number, fiber in PERCENT_FIRST.findall(text)}


def supported_claims(text, facts):
    """Reject ungrounded numbers with specification units even when the model ID contains that number."""
    text = normalize_ratios(text)
    claims = extract(text)
    if re.search(r"\d+\s*[%％]", text):
        pairs = composition_pairs(text)
        if pairs or re.search(rf"{FIBER}\s*(?:的)?(?:含量|比例|占比|占)", text):
            if (not pairs or len(PERCENT_FIRST.findall(text)) != len(re.findall(r"[%％]", text))
                    or len({fiber for fiber, _ in pairs}) != len(pairs)
                    or not any(pairs <= composition_pairs(item.get("composition", {}).get("value", ""))
                               for item in facts)):
                return False
            if "composition" in claims and composition_pairs(claims["composition"]["value"]) == pairs:
                claims.pop("composition", None)
    for key, value in claims.items():
        if not any(item.get(key, {}).get("value") == value["value"] for item in facts):
            return False
    for field, unit in (("weight_gsm", r"克\s*/\s*平方米|g/m²|gsm"), ("width_cm", "厘米|cm")):
        for number in re.findall(r"(\d+(?:\.\d+)?)\s*(?:" + unit + ")", text, re.I):
            if not any(item.get(field, {}).get("value") == float(number) for item in facts):
                return False
    return True
