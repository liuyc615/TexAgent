"""Query rewrite diagnostics based on the query actually sent to retrieval."""
import re
from statistics import fmean

METRICS = ("rewrite_coverage", "rewrite_entity_preservation", "rewrite_contamination", "rewrite_intent_alignment")
VERSION = "query-rewrite-2"
TARGETS = {"rewrite_coverage": .90, "rewrite_entity_preservation": 1,
           "rewrite_contamination": 0, "rewrite_intent_alignment": .90}


def _text(value):
    return str(value or "").casefold()


def _contains(text, value):
    return _text(value).strip() in _text(text)


def score(result):
    expected = result.get("expected", {}).get("query_rewrite")
    if not expected or not result.get("turns"):
        return {}
    turns = result["turns"]
    trace = turns[-1].get("ranking")
    if not trace or not trace.get("query"):
        return {key: None for key in METRICS}
    query = trace["query"]
    required = expected.get("required_terms", [])
    forbidden = expected.get("forbidden_terms", [])
    entities = expected.get("preserve_entities", {})
    intent = expected.get("intent_terms", [])
    coverage = sum(_contains(query, value) for value in required) / len(required) if required else None
    entity_values = [value for value in entities.values() if value]
    missing = [v for v in entity_values if not re.search(
        r"(?<![a-z0-9-])" + re.escape(v) + r"(?![a-z0-9-])", query, re.I)]
    entity_score = 1 - len(missing)/len(entity_values) if entity_values else None
    original = trace.get("original", turns[-1].get("question", "")).strip()
    extension = query[len(original):] if query.startswith(original) else query
    introduced = [word for word in forbidden if _contains(extension, word)]
    contamination = int(bool(introduced)) if forbidden else None
    alignment = sum(_contains(query, value) for value in intent) / len(intent) if intent else None
    result["query_rewrite_trace"] = {"query": query, "original": original, "introduced": introduced,
                                     "missing_entities": missing,
                                     "missing_terms": [v for v in dict.fromkeys(required+intent) if not _contains(query,v)],
                                     "required_terms": required,
                                     "forbidden_terms": forbidden, "preserve_entities": entities,
                                     "intent_terms": intent}
    return {"rewrite_coverage": coverage, "rewrite_entity_preservation": entity_score,
            "rewrite_contamination": contamination, "rewrite_intent_alignment": alignment}


def summarize(rows):
    values = {key: [] for key in METRICS}
    for row in rows:
        for sample in row.get("samples") or [row]:
            scores = sample.get("scores", {})
            for key in METRICS:
                value = scores.get(key, {}).get("score")
                if value is not None:
                    values[key].append(value)
    result = {}
    for key, items in values.items():
        if items:
            threshold = TARGETS[key]
            result[key] = {"mean": fmean(items), "count": len(items),
                           "passed": sum((v <= threshold if key == "rewrite_contamination" else v >= threshold) for v in items),
                           "threshold": threshold}
    return result
