import time

from app.agent.state import WorkflowState
from app.agent.trace import append_trace


def risk_check(state: WorkflowState) -> dict:
    started = time.perf_counter()
    risk = state["risk_level"]
    route_name = state["route"]
    reason = None
    for result in state["evidence"]:
        if result["kind"] == "stock" and state["intent"] == "stock" and result["status"] != "ok":
            route_name, risk = (
                ("review", "medium")
                if result["status"] in {"stale", "timeout", "not_found"}
                else ("clarify", "medium")
            )
            reason = f"STOCK_{result['status']}".upper()
    if any(item.get("degraded") for item in state["evidence"]):
        route_name, reason = "review", "DEGRADED"
    elif route_name == "auto" and state.get("spec_check", {}).get("reason") in {
        "PARTIAL_SUPPORT",
        "CONFLICT",
    }:
        route_name, reason = "review", state["spec_check"]["reason"]
    elif route_name == "auto" and any(
        item.get("imported") or item.get("manual") for item in state["evidence"]
    ):
        route_name, reason = "review", "IMPORTED_KNOWLEDGE_REVIEW"
    elif route_name == "auto" and state.get("spec_check", {}).get("reason"):
        route_name, reason = "review", state["spec_check"]["reason"]
    elif (
        route_name == "auto"
        and state["intent"] == "spec"
        and not any(
            item["kind"] == "knowledge"
            and item["status"] == "ok"
            and item["product_id"] == state["entities"]["product_id"]
            for item in state["evidence"]
        )
    ):
        route_name, reason = "review", "NO_EVIDENCE"
    if route_name == "review" and risk == "low":
        risk = "medium"
    return {
        "route": route_name,
        "risk_level": risk,
        "trace_events": append_trace(
            state,
            "risk_check",
            started,
            {"evidence_count": len(state["evidence"]), "route": state["route"]},
            {"route": route_name, "risk_level": risk, "reason_code": reason},
        ),
    }
