import time

from app.agent.runtime import WorkflowRuntime
from app.agent.state import WorkflowState
from app.agent.tools.knowledge import query_knowledge
from app.agent.tools.order import query_order
from app.agent.tools.stock import query_colors, query_stock
from app.agent.trace import append_trace


def query_business_data(state: WorkflowState, *, ctx: WorkflowRuntime) -> dict:
    started = time.perf_counter()
    batch = state["batch"]
    db = ctx.db
    entities = dict(state["entities"])
    evidence: list[dict[str, object]] = []
    references: list[str] = []
    staff_references: list[str] = []
    knowledge_trace = None
    spec_check = {}
    queries = state["required_queries"]
    for query_name in queries:
        offset = len(evidence)
        capture_call = (
            query_name in {"stock", "knowledge", "order"} and "evaluation_calls" in db.info
        )
        if capture_call:
            db.info["evaluation_calls"].append(
                {
                    "tool": query_name,
                    "arguments": dict(entities),
                    "status": "started",
                }
            )
        if query_name == "stock" and state.get("color_mode"):
            mode = state["color_mode"]
            if capture_call:
                db.info["evaluation_calls"][-1]["arguments"]["color_mode"] = mode
            result = query_colors(db, batch, entities["product_id"], mode)
            evidence.append(result)
            if result.get("reference"):
                references.append(result["reference"])
        elif query_name == "stock":
            result, reference = query_stock(db, batch, entities)
            evidence.append(result)
            if reference:
                references.append(reference)
        elif query_name == "knowledge":
            knowledge = query_knowledge(ctx, state, entities, capture_call)
            knowledge_trace = knowledge.trace
            if knowledge.spec_check:
                spec_check = knowledge.spec_check
            evidence.extend(knowledge.evidence)
            references.extend(knowledge.references)
            staff_references.extend(knowledge.staff_references)
        elif query_name == "order":
            order, bindings = query_order(db, state, entities)
            evidence.append(order)
            if order["status"] == "ok":
                entities.update(bindings)
                references.append(f"order:{order['order_id']}")
        if capture_call:
            db.info["evaluation_calls"][-1]["status"] = (
                evidence[offset]["status"] if len(evidence) > offset else "no_result"
            )
    return {
        "entities": entities,
        "evidence": evidence,
        "spec_check": spec_check,
        "evidence_refs": references,
        "staff_evidence_refs": staff_references,
        "trace_events": append_trace(
            state,
            "query",
            started,
            {"queries": queries},
            {
                "results": [
                    {k: v for k, v in item.items() if k not in {"body", "approved"}}
                    for item in evidence
                ],
                **({"knowledge": knowledge_trace} if knowledge_trace else {}),
            },
            status="degraded" if knowledge_trace and knowledge_trace["degraded"] else "succeeded",
            error_code=knowledge_trace["error_code"] if knowledge_trace else None,
        ),
    }
