import time

from app.agent.entities import HANDOFF_TERMS, STOCK_TERMS, missing_slots, product_ids
from app.agent.state import WorkflowState
from app.agent.trace import append_trace


def _task_complexity(intent, secondary, queries, route):
    if route in {"handoff", "human_only"} or {intent, *secondary} - {"stock", "order", "spec"}:
        return "policy"
    return "complex" if secondary or len(queries) > 1 else "simple"


def route(state: WorkflowState) -> dict:
    started = time.perf_counter()
    intent = state["intent"]
    entities = state["entities"]
    queries: list[str] = []
    route_name = "auto"
    risk = "low"
    if state["conversation"].owner_mode in {"human", "pending_takeover"}:
        route_name, risk = "handoff", "high"
    elif state["conversation"].owner_mode == "human_copilot":
        route_name, risk = "human_only", "high"
    elif intent in {"quality", "cert", "after_sales"}:
        route_name, risk = "review", "high"
        queries = ["knowledge"]
        if intent == "quality" and entities.get("order_id"):
            queries = ["customer", "order", "knowledge"]
        elif intent == "cert" and entities.get("order_id"):
            queries = ["order", "knowledge"]
    elif intent == "delivery":
        route_name, risk = "review", "medium"
        if entities.get("order_id"):
            queries = ["order"]
        if (
            any(term in state["message"].content.casefold() for term in STOCK_TERMS)
            and entities.get("product_id")
            and entities.get("color_code")
        ):
            queries = ["stock"]
    elif intent == "stock":
        if not entities.get("product_id") or not entities.get("color_code"):
            route_name, risk = "clarify", "medium"
        else:
            queries = ["stock"]
    elif intent == "spec":
        if not entities.get("product_id"):
            route_name, risk = "clarify", "low"
        else:
            queries = ["knowledge"]
    elif intent == "order":
        route_name, risk = ("review", "medium") if entities.get("order_id") else ("clarify", "low")
        if entities.get("order_id"):
            queries = ["order"]
    elif intent == "other":
        route_name, risk = (
            ("handoff", "high")
            if any(term in state["message"].content.casefold() for term in HANDOFF_TERMS)
            else ("review", "medium")
        )
    secondary_intents = (
        [] if route_name in {"handoff", "human_only"} else list(state["additional_intents"])
    )
    if (
        intent in {"stock", "spec"}
        and entities.get("order_id")
        and "order" not in secondary_intents
        and route_name not in {"handoff", "human_only"}
    ):
        secondary_intents.append("order")
    for secondary in secondary_intents:
        if secondary == "stock" and entities.get("product_id") and entities.get("color_code"):
            queries.append("stock")
        elif secondary in {"spec", "cert"} and entities.get("product_id"):
            queries.append("knowledge")
        elif secondary == "order" and entities.get("order_id"):
            queries.append("order")
    if secondary_intents:
        queries = list(dict.fromkeys(queries))
        route_name, risk = "review", "high"
    products = product_ids(state["message"].content)
    if len(products) > 1 and intent == "spec" and not secondary_intents and route_name not in {"handoff", "human_only"}:
        route_name, risk = "review", "high"
        queries = ["knowledge"]
    complexity = _task_complexity(intent, secondary_intents, queries, route_name)
    bindings = []
    if complexity == "complex" and entities.get("order_id") and "order" in queries:
        for name, tool in (("stock", "stock"), ("spec", "knowledge")):
            if name in [intent, *secondary_intents] and missing_slots(name, entities):
                bindings.append(tool)
                if tool not in queries:
                    queries.append(tool)
    return {
        "additional_intents": secondary_intents,
        "order_bindings": bindings,
        "route": route_name,
        "risk_level": risk,
        "required_queries": queries,
        "complexity": complexity,
        "trace_events": append_trace(
            state,
            "route",
            started,
            {"intent": intent},
            {
                "route": route_name,
                "queries": queries,
                "risk_level": risk,
                "product_ids": list(products),
                "complexity": complexity,
                "missing_slots": missing_slots(intent, entities) if route_name == "clarify" else [],
                "additional_intents": secondary_intents,
            },
        ),
    }


def query_next(state: WorkflowState) -> str:
    if state["complexity"] == "complex":
        return "plan"
    return "query" if state["required_queries"] else "risk_check"
