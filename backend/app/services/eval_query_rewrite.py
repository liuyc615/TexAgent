"""Query rewrite diagnostics based on the query actually sent to retrieval."""
from statistics import fmean

METRICS = ("rewrite_coverage", "rewrite_entity_preservation", "rewrite_contamination", "rewrite_intent_alignment")
VERSION = "query-rewrite-1"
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
    trace = next((t.get("ranking") for t in reversed(turns) if t.get("ranking")), None)
    if not trace or not trace.get("query"):
        return {key: None for key in METRICS}
    query = trace["query"]
    required = expected.get("required_terms", [])
    forbidden = expected.get("forbidden_terms", [])
    entities = expected.get("preserve_entities", {})
    intent = expected.get("intent_terms", [])
    coverage = sum(_contains(query, value) for value in required) / len(required) if required else None
    entity_values = [value for value in entities.values() if value]
    entity_score = sum(_contains(query, value) for value in entity_values) / len(entity_values) if entity_values else None
    contamination = int(any(_contains(query, value) for value in forbidden)) if forbidden else None
    alignment = sum(_contains(query, value) for value in intent) / len(intent) if intent else None
    result["query_rewrite_trace"] = {"query": query, "required_terms": required,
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
