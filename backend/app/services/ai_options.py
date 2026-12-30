"""Batch-specific model options. Credentials and spending limits stay on the server."""
from datetime import datetime

from fastapi import HTTPException

from app.core.config import Settings
from app.core.timezone import SHANGHAI
from app.schemas import AIOptions

INSTRUCTIONS = ("reply_instructions", "intent_instructions")
MODEL_FIELDS = {
    "understanding_enabled": "deepseek_enable_understanding",
    "temperature": "deepseek_temperature",
    "max_tokens": "deepseek_max_tokens",
    "timeout_seconds": "deepseek_timeout_seconds",
    "knowledge_top_k": "knowledge_top_k",
    "knowledge_min_cosine": "knowledge_min_cosine",
    "reranker_top_n": "reranker_top_n",
    "reranker_timeout_ms": "reranker_timeout_ms",
}


def default_retrieval(settings: Settings) -> str:
    if settings.embedding_mode != "local":
        return "keyword"
    return "hybrid" if settings.retrieval_mode == "auto" else settings.retrieval_mode


def model_settings(settings: Settings, policy: dict) -> Settings:
    overrides = {attr: policy[key] for key, attr in MODEL_FIELDS.items() if key in policy}
    if not policy.get("rerank_enabled", True):
        overrides["reranker_mode"] = "off"
    if "retrieval_mode" in policy:
        overrides["retrieval_mode"] = policy["retrieval_mode"]
    return settings.model_copy(update=overrides) if overrides else settings


def effective_options(batch, settings: Settings) -> dict:
    defaults = {key: getattr(settings, attr) for key, attr in MODEL_FIELDS.items()}
    return {
        "retrieval_mode": default_retrieval(settings),
        "rerank_enabled": settings.reranker_mode == "local" and settings.embedding_mode == "local",
        **defaults, "generation_enabled": True, "retry_enabled": True,
        "planning_enabled": False,
        "query_rewrite_enabled": True,
        "knowledge_min_lexical_score": settings.knowledge_min_lexical_score,
        "reply_instructions": "", "intent_instructions": "",
        **{key: val for key, val in batch.policy.items() if key in AIOptions.model_fields},
        **(batch.configuration or {}).get("ai_instructions", {}),
    }


def merge_options(batch, changes: dict) -> tuple[dict, dict]:
    # Keep private prompt additions out of the general /demo-batches/current response.
    changes = changes.copy()
    config = dict(batch.configuration or {})
    prompts = dict(config.get("ai_instructions", {}))
    for name in INSTRUCTIONS:
        if name in changes:
            prompts[name] = changes.pop(name).strip()
    policy = {**batch.policy, **changes}
    if policy["auto_paused"] and policy["suggest_only"] and {"auto_paused", "suggest_only"} & changes.keys():
        raise HTTPException(422, {"code": "INVALID_MODE", "message": "暂停和仅建议不能同时启用"})
    config.update(workspace=policy, ai_instructions=prompts)
    return policy, config


def record_revision(config: dict, before: dict, after: dict, actor_id: str, version: int) -> None:
    if before == after:
        return
    history = config.get("ai_revisions", [])
    # Capture the actual pre-publish settings when upgrading an older policy schema.
    if not history or history[0]["version"] != version - 1:
        history = [{"version": version - 1, "options": before, "actor": None, "at": None}, *history]
    elif before.keys() - history[0]["options"].keys():
        history = [{**history[0], "options": {**before, **history[0]["options"]}}, *history[1:]]
    config["ai_revisions"] = [{
        "version": version, "options": after, "actor": actor_id,
        "at": datetime.now(SHANGHAI).isoformat(),
    }, *history[:19]]
