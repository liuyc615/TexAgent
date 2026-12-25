import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def local_encoder() -> Any | None:
    settings = get_settings()
    if settings.embedding_mode != "local" or not settings.embedding_model_path:
        return None
    model_path = Path(settings.embedding_model_path)
    if not model_path.is_absolute():
        model_path = Path(__file__).resolve().parents[3] / model_path
    if not model_path.is_dir():
        logger.warning("local embedding model path does not exist, keyword fallback enabled", extra={"model_path": str(model_path)})
        return None
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        logger.warning("sentence-transformers is not installed, keyword fallback enabled")
        return None
    try:
        return SentenceTransformer(
            str(model_path),
            device="cpu",
            model_kwargs={"local_files_only": True},
        )
    except Exception:
        logger.exception("local embedding model could not be loaded")
        return None


def encode_texts(texts: list[str]) -> list[list[float]] | None:
    encoder = local_encoder()
    if encoder is None:
        return None
    try:
        vectors = encoder.encode(texts, normalize_embeddings=True, convert_to_numpy=True)
        result = [[float(value) for value in vector] for vector in vectors]
        if any(len(vector) != 512 for vector in result):
            raise ValueError("BGE-small-zh-v1.5 must return 512-dimensional vectors")
        return result
    except Exception:
        logger.exception("local embedding encode failed, keyword fallback enabled")
        return None
