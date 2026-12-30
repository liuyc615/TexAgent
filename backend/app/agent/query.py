import time
from decimal import Decimal

from app.agent.runtime import WorkflowRuntime
from app.agent.state import WorkflowState
from app.agent.tools.knowledge import query_knowledge
from app.agent.tools.order import query_order
from app.agent.tools.stock import query_stock
from app.agent.trace import append_trace


def skip_reason(
    state: WorkflowState, index: int, results: list[dict], evidence: list[dict]
) -> str | None:
    step = state["plan_steps"][index]
    if any(results[dep]["status"] != "ok" for dep in step["depends_on"]):
        return "dependency_failed"
    if index and state.get("stock_gate"):
        gate = state["stock_gate"]
        amount = Decimal(evidence[0]["available_quantity"])
        limit = Decimal(gate["meters"])
        if amount < limit or (gate["operator"] == "gt" and amount == limit):
            return "condition_not_met"
    return None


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
    results = []
    steps = state.get("plan_steps")
    queries = [s["tool"] for s in steps] if steps else state["required_queries"]
    for index, query_name in enumerate(queries):
        if steps:
            reason = skip_reason(state, index, results, evidence)
            if reason:
                results.append({"tool": query_name, "status": reason})
                continue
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
        if query_name == "stock":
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
            if order["status"] == "entity_conflict":
                if capture_call:
                    db.info["evaluation_calls"][-1]["status"] = "entity_conflict"
                results.append({"tool": "order", "status": "entity_conflict"})
                continue
            if order["status"] == "ok":
                entities.update(bindings)
                references.append(f"order:{order['order_id']}")
        if capture_call:
            db.info["evaluation_calls"][-1]["status"] = (
                evidence[offset]["status"] if len(evidence) > offset else "no_result"
            )
        if steps:
            status = evidence[offset]["status"]
            if query_name == "knowledge":
                status = (
                    "degraded"
                    if knowledge_trace["degraded"]
                    else spec_check.get("reason") or status
                )
            results.append({"tool": query_name, "status": status})
    return {
        "plan_results": results,
        "entities": entities,
        "evidence": evidence,
        "spec_check": spec_check,
        "evidence_refs": references,
        "staff_evidence_refs": staff_references,
        "trace_events": append_trace(
            state,
            "query",
            started,
            {
                "queries": [
                    r["tool"]
                    for r in results
                    if r["status"] not in {"dependency_failed", "condition_not_met"}
                ]
                if steps
                else queries
            },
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
