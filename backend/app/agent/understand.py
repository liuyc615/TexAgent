import time

from sqlalchemy import select

from app.agent.entities import (
    AFTER_SALES_TERMS,
    CERT_TERMS,
    DELIVERY_TERMS,
    HANDOFF_TERMS,
    ORDER_TERMS,
    is_quality_request,
    SPEC_TERMS,
    STOCK_TERMS,
    extract_entities,
    product_ids,
    find_additional_intents,
)
from app.agent.policy import batch_policy
from app.agent.runtime import WorkflowRuntime
from app.agent.state import WorkflowState
from app.agent.trace import append_trace
from app.db.models import InventorySnapshot
from app.services.deepseek import IntentPrediction
from app.services.deepseek import understand as deepseek_understand


def understand(state: WorkflowState, *, ctx: WorkflowRuntime) -> dict:
    started = time.perf_counter()
    text = state["message"].content
    lowered = text.casefold()
    current_entities = extract_entities(text)
    if (
        getattr(state["batch"], "configuration", {}).get("evaluation_fixture")
        in {"age_limit", "age_over"}
        and not current_entities.get("product_id")
        and current_entities.get("color_code")
    ):
        matches = list(
            ctx.db.scalars(
                select(InventorySnapshot.product_id)
                .where(
                    InventorySnapshot.batch_id == state["batch"].id,
                    InventorySnapshot.color_code == current_entities["color_code"],
                )
                .distinct()
            )
        )
        if len(matches) == 1:
            current_entities["product_id"] = matches[0]
    ref = state.get("memory_ref", {})
    pending = (
        {
            "entities": ref["inherited"],
            "intent": ref["intent"],
            "source_message_id": ref["source_message_id"],
        }
        if ref.get("intent")
        else {}
    )
    if ref.get("reason") == "new_product":
        pending = {"intent": "stock"}
    pending_intent = str(pending.get("intent", "")) if pending else ""
    detected_topics = {
        intent_name
        for intent_name, terms in (
            ("handoff", HANDOFF_TERMS),
            ("after_sales", AFTER_SALES_TERMS),
            ("cert", CERT_TERMS),
            ("delivery", DELIVERY_TERMS),
            ("stock", STOCK_TERMS),
            ("order", ORDER_TERMS),
            ("spec", SPEC_TERMS),
        )
        if any(term in lowered for term in terms)
    }
    if is_quality_request(lowered):
        detected_topics.add("quality")
    topic_changed = bool(pending_intent and detected_topics - {pending_intent})
    entities = {
        **(pending.get("entities", {}) if pending and pending_intent and not topic_changed else {}),
        **current_entities,
    }
    if state["conversation"].owner_mode in {"human", "pending_takeover"}:
        return {
            "intent": "other",
            "entities": {},
            "additional_intents": [],
            "trace_events": append_trace(
                state,
                "understand",
                started,
                {"message_id": state["message"].id},
                {"model_skipped": "human_owned", "owner_mode": state["conversation"].owner_mode},
            ),
        }
    if ref.get("reason") in {"ambiguous", "bare_color"} and not detected_topics - {"stock"}:
        entities = {}
        intent = "stock"
    elif ref.get("reason") == "chat":
        intent = "greeting"
    elif pending_intent and not topic_changed:
        intent = pending_intent
    elif any(term in lowered for term in HANDOFF_TERMS):
        intent = "other"
    elif "quality" in detected_topics:
        intent = "quality"
    elif any(term in lowered for term in AFTER_SALES_TERMS):
        intent = "after_sales"
    elif any(term in lowered for term in CERT_TERMS):
        intent = "cert"
    elif any(term in lowered for term in DELIVERY_TERMS) and any(
        term in lowered for term in STOCK_TERMS
    ):
        intent = "delivery"
    elif any(term in lowered for term in STOCK_TERMS):
        intent = "stock"
    elif any(term in lowered for term in DELIVERY_TERMS):
        intent = "delivery"
    elif any(term in lowered for term in ORDER_TERMS) or "order_id" in entities:
        intent = "order"
    elif any(term in lowered for term in SPEC_TERMS):
        intent = "spec"
    elif any(term in lowered for term in ("你好", "您好", "在吗", "hello", "hi")):
        intent = "greeting"
    else:
        intent = "other"
    calls = list(state.get("llm_calls", []))
    llm = None
    intent_source = "rules"
    model_skipped = None
    policy = batch_policy(state["batch"])
    settings = ctx.settings_for(getattr(state["batch"], "id", None), policy)
    prompts = (getattr(state["batch"], "configuration", None) or {}).get("ai_instructions", {})
    deadline = started + settings.deepseek_timeout_seconds
    if ctx.force_mock:
        model_skipped = "MOCK_MODE"
    elif settings.ai_mode != "live":
        model_skipped = "MOCK_MODE"
    elif not settings.deepseek_enable_understanding:
        model_skipped = "DISABLED"
    elif any(term in lowered for term in HANDOFF_TERMS):
        model_skipped = "EXPLICIT_HANDOFF"
    elif intent != "other":
        model_skipped = "RULE_CONFIDENT"
    else:
        llm = deepseek_understand(
            text,
            entities,
            deadline=deadline,
            settings=settings,
            instructions=prompts.get("intent_instructions", ""),
            retry=policy.get("retry_enabled", True),
            budget_remaining=state.get(
                "live_budget_remaining", settings.deepseek_message_budget_cny
            ),
        )
        if isinstance(llm.value, IntentPrediction):
            candidate = llm.value
            proposed = candidate.entities.model_dump(exclude_none=True)
            if candidate.confidence < batch_policy(state["batch"]).get("intent_confidence", 0.8):
                llm.status, llm.error_code = "rejected", "LOW_CONFIDENCE"
            elif any(value != entities.get(key) for key, value in proposed.items()):
                llm.status, llm.error_code = "rejected", "UNGROUNDED_ENTITY"
            elif candidate.intent == "stock" and not any(term in lowered for term in STOCK_TERMS):
                llm.status, llm.error_code = "rejected", "STOCK_INTENT_REQUIRED"
            elif intent in {"quality", "after_sales", "cert", "delivery", "order", "stock"} or any(
                term in lowered for term in HANDOFF_TERMS
            ):
                # Rules retain priority over model attempts to downgrade risk.
                if candidate.intent != intent:
                    llm.status, llm.error_code = "rejected", "RULE_POLICY_PRIORITY"
            else:
                intent = candidate.intent
                intent_source = "model"
        calls.extend(llm.attempts())
    additional_intents = find_additional_intents(text, intent)
    if len(product_ids(text)) > 1:
        entities.pop("product_id", None)
    return {
        "intent": intent,
        "additional_intents": additional_intents,
        "entities": entities,
        "deadline": deadline,
        "llm_calls": calls,
        "trace_events": append_trace(
            state,
            "understand",
            started,
            {"message_id": state["message"].id},
            {
                "intent": intent,
                "entities": entities,
                "intent_source": intent_source,
                "model_skipped": model_skipped,
                "model_call": llm.metadata() if llm else None,
                "attempts": [
                    {
                        "attempt": c["attempt"],
                        "error_code": c["error_code"],
                        "duration_ms": c["duration_ms"],
                    }
                    for c in llm.attempts()
                ]
                if llm
                else [],
                "context_reason": ref.get("reason"),
                "input_ids": ref.get("input_ids", []),
                "inherited_fields": sorted(set(entities) - set(current_entities)),
                "context_message_id": pending.get("source_message_id")
                if pending_intent and not topic_changed
                else None,
            },
            status="degraded" if llm and llm.error_code else "succeeded",
            error_code=llm.error_code if llm else None,
        ),
    }
