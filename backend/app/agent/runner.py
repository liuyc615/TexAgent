import time
from collections.abc import Callable
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.delivery import record_delivery
from app.agent.entities import extract_entities
from app.agent.policy import batch_policy, policy_block
from app.agent.state import WorkflowState
from app.core.config import Settings
from app.db.models import (
    AiRun,
    Conversation,
    DemoBatch,
    Message,
)
from app.services import conversation_memory as memory
from app.services.deepseek import (
    PROMPT_VERSION,
    summarize_calls,
)


def review_policy(
    db: Session, batch: DemoBatch, result: WorkflowState, ref: dict, initial_policy: dict
) -> dict:
    if ref.get("reason") == "follow" and result["route"] == "auto":
        result.update(route="review", risk_level="medium")
        result["trace_events"].append(
            {
                "sequence_no": len(result["trace_events"]) + 1,
                "node": "policy_check",
                "status": "succeeded",
                "input_summary": {"route": "auto"},
                "duration_ms": 0,
                "output_summary": {
                    "route": "review",
                    "reason_code": "CONTEXT_REVIEW",
                    "auto_send": False,
                },
            }
        )
    # The graph may have spent seconds on retrieval or cloud calls. Read the committed
    # policy again and serialize the short outbound write with workspace updates.
    if isinstance(batch, DemoBatch):
        db.refresh(batch, with_for_update={"read": True})
        if batch.status != "active":
            from fastapi import HTTPException

            raise HTTPException(409, {"code": "BATCH_CHANGED", "message": "批次已冻结，请刷新页面"})
    route_name = result["route"]
    policy = batch_policy(batch)
    policy_reason = policy_block(
        route_name, result["intent"], policy, initial_policy.get("version")
    )
    if policy_reason:
        state_route = route_name
        route_name = "review"
        result["route"] = route_name
        result["risk_level"] = "medium"
        result["trace_events"].append(
            {
                "sequence_no": len(result["trace_events"]) + 1,
                "node": "policy_check",
                "status": "succeeded",
                "input_summary": {
                    "route": state_route,
                    "intent": result["intent"],
                    "initial_version": initial_policy.get("version"),
                    "version": policy.get("version"),
                },
                "output_summary": {
                    "route": "review",
                    "reason_code": policy_reason,
                    "auto_send": False,
                },
                "duration_ms": 0,
            }
        )
    return policy


def run_message(
    db: Session,
    batch: DemoBatch,
    message: Message,
    conversation: Conversation,
    *,
    build_workflow: Callable,
    resolve_settings: Callable[[Session, DemoBatch, bool], Settings],
) -> AiRun:
    """Own the claim, budget, graph invocation and final transaction for one inbound message."""
    persisted = isinstance(conversation, Conversation)
    if persisted:
        db.refresh(conversation, with_for_update=True)
    existing = db.scalar(
        select(AiRun)
        .where(AiRun.batch_id == batch.id, AiRun.message_id == message.id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    claimed = None
    ref = {}
    work_message = message
    if persisted:
        claimed, token, text = memory.claim(
            db, batch, conversation, message, existing, extract_entities
        )
        if not token:
            return claimed
        run_id, trace_id = claimed.id, claimed.trace_id
        ref = claimed.context_ref
        if text != message.content:
            work_message = Message(id=message.id, content=text, created_at=message.created_at)
    elif existing:
        return existing
    else:
        run_id, trace_id = f"AR-{uuid4().hex[:16]}", f"TR-{uuid4().hex[:16]}"
    reservation_id = (
        run_id if not claimed or claimed.attempt_count == 1 else f"{run_id}-{claimed.attempt_count}"
    )
    evaluation = (
        getattr(batch, "purpose", None) == "evaluation"
        and db.info.get("offline_evaluation") is True
    )
    settings = resolve_settings(db, batch, evaluation)
    live_budget = settings.deepseek_message_budget_cny
    budget_block_reason = None
    budget_reserved = Decimal(0)
    initial_policy = batch_policy(batch)
    if (
        not evaluation
        and settings.ai_mode == "live"
        and (
            initial_policy.get("generation_enabled", True)
            or initial_policy.get("understanding_enabled", settings.deepseek_enable_understanding)
        )
    ):
        from app.services.model_budget import reserve

        budget_reserved, budget_block_reason = reserve(
            reservation_id,
            settings.deepseek_message_budget_cny,
            settings.deepseek_rolling_budget_cny,
        )
        live_budget = budget_reserved
    started = time.perf_counter()
    state: WorkflowState = {
        "batch": batch,
        "message": work_message,
        "memory_ref": ref,
        "conversation": conversation,
        "intent": "other",
        "additional_intents": [],
        "entities": {},
        "route": "review",
        "risk_level": "medium",
        "required_queries": [],
        "evidence_refs": [],
        "staff_evidence_refs": [],
        "evidence": [],
        "trace_events": [],
        "llm_calls": [],
        "live_budget_remaining": live_budget,
        "live_budget_block_reason": budget_block_reason,
    }
    if evaluation and settings.ai_mode == "live" and not db.info.get("eval_prepaid"):
        raise RuntimeError("evaluation budget not reserved")
    graph = (
        build_workflow(db, force_mock=True, runtime=settings)
        if evaluation and settings.ai_mode == "mock"
        else build_workflow(db, runtime=settings)
    )
    result = graph.invoke(state)
    policy = review_policy(db, batch, result, ref, initial_policy)
    route_name = result["route"]
    needs_review = route_name in {"review", "handoff", "human_only"}
    usage_summary = summarize_calls(result.get("llm_calls", []))
    values = dict(
        batch_id=batch.id,
        id=run_id,
        trace_id=trace_id,
        conversation_id=conversation.id,
        message_id=message.id,
        intent=result["intent"],
        additional_intents=result.get("additional_intents", []),
        entities=result["entities"],
        route=route_name,
        risk_level=result["risk_level"],
        required_queries=result["required_queries"],
        evidence_refs=result["evidence_refs"],
        staff_evidence_refs=result.get("staff_evidence_refs", []),
        state="waiting_review" if needs_review else "succeeded",
        reply_draft=result.get("reply_draft"),
        original_reply_draft=result.get("reply_draft"),
        prompt_version=PROMPT_VERSION if result.get("llm_calls") else "mock-rules-v1",
        model_mode=usage_summary["mode"],
        input_tokens=usage_summary["input_tokens"],
        output_tokens=usage_summary["output_tokens"],
        estimated_cost_cny=(
            None
            if usage_summary["metadata"]["cost_status"] == "incomplete"
            and not any(
                call.get("estimated_cost_cny") is not None
                for call in result.get("llm_calls", [])
                if call.get("attempted")
            )
            else usage_summary["estimated_cost"]
        ),
        model_metadata={
            **usage_summary["metadata"],
            **({"color_mode": result["color_mode"]} if result.get("color_mode") else {}),
            "workflow_version": "unified",
            **({"execution": result["execution_meta"]} if result.get("execution_meta") else {}),
            "policy_version": policy.get("version"),
            "generation_policy_version": initial_policy.get("version"),
            "copilot_mode": conversation.owner_mode == "human_copilot",
            "rolling_budget_reserved_cny": str(budget_reserved),
            "rolling_budget_block_reason": budget_block_reason,
        },
        duration_ms=0,  # Finalized after the optional simulated outbound write.
    )
    if claimed:
        db.refresh(conversation, with_for_update=True)
        db.refresh(claimed, with_for_update=True)
        if settings.ai_mode == "live" and budget_reserved > 0:
            from app.services.model_budget import finalize

            finalize(reservation_id, usage_summary["metadata"]["calls"])
        if claimed.execution_token != token or claimed.state != "running":
            return claimed
        run = claimed
        run.lease_until = run.execution_token = None
        if (
            not memory.current(conversation, ref, batch.clock_now)
            or conversation.owner_mode != ref["owner"]
            or (conversation.contact_identity_id and not memory.valid_identity(db, conversation))
        ):
            run.state = "invalidated"
            for name in (
                "input_tokens",
                "output_tokens",
                "estimated_cost_cny",
                "model_metadata",
                "model_mode",
            ):
                setattr(run, name, values[name])
            db.commit()
            return run
        for name, value in values.items():
            setattr(run, name, value)
    else:
        run = AiRun(**values)
        db.add(run)
    db.flush()
    record_delivery(
        db,
        batch,
        conversation,
        message,
        run,
        result,
        claimed=bool(claimed),
        ref=ref,
        policy=policy,
        needs_review=needs_review,
    )
    run.duration_ms = max(0, round((time.perf_counter() - started) * 1000))
    db.commit()
    db.refresh(run)
    if not claimed and settings.ai_mode == "live" and budget_reserved > 0:
        from app.services.model_budget import finalize

        finalize(run.id, usage_summary["metadata"]["calls"])
    return run
