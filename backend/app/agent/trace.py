import time

from app.agent.state import WorkflowState


def append_trace(
    state: WorkflowState,
    node: str,
    started: float,
    input_summary: dict,
    output_summary: dict,
    *,
    status: str = "succeeded",
    error_code: str | None = None,
) -> list[dict[str, object]]:
    elapsed_us = max(0, round((time.perf_counter() - started) * 1_000_000))
    events = list(state.get("trace_events", []))
    events.append(
        {
            "sequence_no": len(events) + 1,
            "node": node,
            "status": status,
            "error_code": error_code,
            "input_summary": input_summary,
            # Retain sub-millisecond timings in the existing JSON column for fast rule nodes.
            "output_summary": {**output_summary, "_duration_us": elapsed_us},
            "duration_ms": round(elapsed_us / 1000),
        }
    )
    return events
