"""Stable entry points shared by the API, evaluation and model debugging."""

from sqlalchemy.orm import Session

from app.agent import runner
from app.agent.entities import extract_entities as _entities
from app.agent.graph import build_graph
from app.agent.policy import policy_block
from app.agent.runtime import WorkflowRuntime
from app.agent.state import WorkflowState
from app.core.config import get_settings
from app.db.models import AiRun, Conversation, DemoBatch, Message
from app.services.model_library import resolve_models

__all__ = [
    "WorkflowState",
    "build_workflow",
    "policy_block",
    "run_message",
    "run_response",
    "_entities",
]


def build_workflow(db: Session, *, force_mock: bool = False, runtime=None):
    def settings_for_batch(batch_id):
        return runtime or resolve_models(db, batch_id, get_settings())

    return build_graph(WorkflowRuntime(db, force_mock, settings_for_batch))


def _resolve_settings(db: Session, batch: DemoBatch, evaluation: bool):
    if evaluation:
        return db.info.get("experiment_settings") or get_settings().model_copy(
            update={
                "ai_mode": "mock",
                "embedding_mode": "mock",
                "reranker_mode": "off",
                "retrieval_mode": "keyword",
                "embedding_endpoint": "",
            }
        )
    else:
        return resolve_models(db, batch.id, get_settings())


def run_message(
    db: Session, batch: DemoBatch, message: Message, conversation: Conversation
) -> AiRun:
    return runner.run_message(
        db,
        batch,
        message,
        conversation,
        build_workflow=build_workflow,
        resolve_settings=_resolve_settings,
    )


def run_response(run: AiRun) -> dict:
    return {
        "run_id": run.id,
        "trace_id": run.trace_id,
        "message_id": run.message_id,
        "state": run.state,
        "low_confidence": any(
            call.get("error_code") == "LOW_CONFIDENCE"
            for call in (run.model_metadata or {}).get("calls", [])
        ),
        "intent": run.intent,
        "additional_intents": run.additional_intents,
        "entities": run.entities,
        "route": run.route,
        "risk_level": run.risk_level,
        "required_queries": run.required_queries,
        "evidence_refs": run.evidence_refs,
        "staff_evidence_refs": run.staff_evidence_refs,
        "reply_draft": run.reply_draft,
        "draft_version": run.reply_draft_version,
        "model_mode": run.model_mode,
        "model_metadata": run.model_metadata,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "estimated_cost_cny": run.estimated_cost_cny,
        "currency": "CNY",
        "legacy_estimated_cost_usd": run.estimated_cost
        if (run.model_metadata or {}).get("currency") != "CNY"
        else None,
        "duration_ms": run.duration_ms,
    }
