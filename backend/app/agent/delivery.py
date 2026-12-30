import time
from datetime import timedelta

from sqlalchemy.orm import Session

from app.agent.state import WorkflowState
from app.db.models import (
    AiRun,
    Conversation,
    DemoBatch,
    Message,
    TraceEvent,
)
from app.services import citations
from app.services import conversation_memory as memory


def record_delivery(
    db: Session,
    batch: DemoBatch,
    conversation: Conversation,
    message: Message,
    run: AiRun,
    result: WorkflowState,
    *,
    claimed: bool,
    ref: dict,
    policy: dict,
    needs_review: bool,
) -> None:
    """Stage citations, trace and simulated delivery in the caller's transaction."""
    run_id = run.id
    route_name = run.route
    captured = citations.capture(run, result)
    db.add_all(captured)
    db.flush()
    adopted = [c for c in captured if c.draft_used]
    if not needs_review and not citations.eligible(db, batch, adopted, run.entities):
        needs_review = True
        run.route = route_name = "review"
        run.state = "waiting_review"
        result["trace_events"].append(
            {
                "sequence_no": len(result["trace_events"]) + 1,
                "node": "policy_check",
                "status": "failed",
                "input_summary": {},
                "duration_ms": 0,
                "output_summary": {"route": "review", "reason_code": "EVIDENCE_STALE"},
            }
        )
    for event in result["trace_events"]:
        db.add(
            TraceEvent(
                batch_id=batch.id,
                id=f"{run_id}-{event['sequence_no']:02d}",
                run_id=run_id,
                sequence_no=event["sequence_no"],
                node=event["node"],
                status=event["status"],
                input_summary=event["input_summary"],
                output_summary=event["output_summary"],
                duration_ms=event["duration_ms"],
                error_code=event.get("error_code"),
            )
        )
    if claimed and ref["reason"] != "chat":
        conversation.conversation_context = {}
        conversation.pending_context = {}
    if needs_review:
        conversation.status = "pending_agent"
        if conversation.owner_mode != "human_copilot":
            conversation.owner_mode = "pending_takeover"
        else:
            conversation.status = "agent_processing"
    elif route_name in {"auto", "clarify"} and run.reply_draft:
        send_started = time.perf_counter()
        outbound_id = f"{run_id}-AI"
        receipt_mode = policy.get("receipt_mode", "success")
        outbound_status = "sent" if receipt_mode == "success" else receipt_mode
        outbound = Message(
            batch_id=batch.id,
            id=outbound_id,
            conversation_id=conversation.id,
            channel=conversation.channel,
            channel_account=conversation.channel_account,
            source_message_id=None,
            direction="outbound",
            status=outbound_status,
            content=run.reply_draft,
            attachment_refs=[],
            evidence_refs=[c.reference for c in adopted],
            created_at=message.created_at + timedelta(microseconds=1),
        )
        if claimed:
            memory.bind(outbound, run, message, conversation)
            memory.delivered(conversation, outbound, batch.clock_now)
        db.add(outbound)
        db.flush([outbound])
        citations.link(db, outbound, adopted, "system")
        send_us = max(0, round((time.perf_counter() - send_started) * 1_000_000))
        db.add(
            TraceEvent(
                batch_id=batch.id,
                id=f"{run_id}-mock-send",
                run_id=run_id,
                sequence_no=len(result["trace_events"]) + 1,
                node="mock_send",
                status="succeeded" if outbound_status == "sent" else "failed",
                input_summary={"route": route_name},
                output_summary={
                    "outbound_message_id": outbound_id,
                    "channel_mode": "mock",
                    "send_status": outbound_status,
                    "_duration_us": send_us,
                },
                duration_ms=round(send_us / 1000),
            )
        )
        if outbound_status == "sent":
            conversation.status = "waiting_customer"
        else:
            run.state = "waiting_review" if outbound_status == "unknown" else "failed"
            conversation.status = "pending_agent"
