"""Process-local startup probes for the default retrieval models."""
import logging
import math

from app.core.config import Settings
from app.services import embeddings, knowledge_reranker
from app.services.model_library import apply_profile, inherited

logger = logging.getLogger(__name__)


def retrieval_defaults(settings: Settings) -> Settings:
    runtime = settings
    profiles = inherited(settings)
    for kind in ("embedding", "reranker"):
        profile = profiles.get(kind)
        if profile and profile.get("enabled") and profile.get("default"):
            runtime = apply_profile(runtime, profile)
    return runtime


def initial_state(settings: Settings) -> dict[str, str]:
    vector = settings.embedding_mode == "local" and settings.retrieval_mode != "keyword"
    rank = vector and settings.retrieval_mode != "vector" and settings.reranker_mode == "local"
    return {
        "embedding": "warming" if vector and not settings.embedding_endpoint else "skipped",
        "reranker": "warming" if rank else "skipped",
    }


def warmup(settings: Settings, state: dict[str, str]) -> None:
    # Use the same cache keys and inference paths as real queries. Never send a probe off-host.
    query = "面料成分"
    for name in state:
        if state[name] != "warming":
            continue
        try:
            if name == "embedding":
                vectors = embeddings.encode_texts([query], settings)
                # encode_texts already checks dimensions and finite values.
                if not vectors or len(vectors) != 1 or not any(vectors[0]):
                    raise ValueError("Invalid embedding probe")
            else:
                # Cold loading and fingerprinting must not consume the online inference timeout.
                knowledge_reranker._load(settings.reranker_model_path or "", settings.reranker_threads)
                result = knowledge_reranker.rerank(query, {"a": "纯棉面料", "b": "库存查询"}, settings)
                if len(result.scores) != 2 or not all(map(math.isfinite, result.scores.values())):
                    raise ValueError("Invalid reranker probe")
        except Exception:
            state[name] = "failed"
            logger.exception("Local %s warmup failed", name)
        else:
            state[name] = "ready"
            logger.info("Local %s ready", name)
