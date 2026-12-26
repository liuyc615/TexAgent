"""Bounded local cross-encoder inference. Never submit raw user text to a remote model."""
import hashlib
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore
from time import monotonic
from typing import Any

from app.core.config import Settings

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="knowledge-rerank")
_slot = BoundedSemaphore(1)


class RerankError(Exception):
    """Safe, fixed reason code for the authorized query trace."""


@dataclass(frozen=True)
class Ranking:
    scores: dict[str, float]
    fingerprint: str


@lru_cache(maxsize=1)
def _load(directory: str) -> tuple[Any, str]:
    path = Path(directory)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[3] / path
    if not directory or not path.is_dir():
        raise RerankError("RERANKER_UNAVAILABLE")
    try:
        from sentence_transformers import CrossEncoder

        model = CrossEncoder(str(path), device="cpu", local_files_only=True)
        # Compute once when loading the model, never during subsequent queries.
        digest = hashlib.sha256(b"knowledge-crossencoder-v1")
        for file in sorted(path.iterdir()):
            if file.suffix in {".json", ".safetensors", ".bin", ".model", ".txt"} and file.is_file():
                digest.update(file.name.encode())
                with file.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
        return model, digest.hexdigest()
    except Exception as exc:
        raise RerankError("RERANKER_UNAVAILABLE") from exc


def _predict(directory: str, query: str, candidates: dict[str, str], deadline: float) -> Ranking:
    model, fingerprint = _load(directory)
    pairs = [(query, text) for text in candidates.values()]
    limit = min(getattr(model, "max_length", None) or 512, model.tokenizer.model_max_length)
    for question, text in pairs:
        if monotonic() >= deadline:
            raise RerankError("RERANKER_TIMEOUT")
        ids = model.tokenizer(question, text, truncation=False)["input_ids"]
        if len(ids) > limit:
            raise RerankError("RERANKER_INPUT_TOO_LONG")
    values = model.predict(pairs, show_progress_bar=False)
    if len(values) != len(pairs):
        raise RerankError("RERANKER_INVALID_OUTPUT")
    scores = {key: float(value) for key, value in zip(candidates, values, strict=True)}
    return Ranking(scores, fingerprint)


def rerank(query: str, candidates: dict[str, str], settings: Settings) -> Ranking:
    deadline = monotonic() + settings.reranker_timeout_ms / 1000
    # A timed-out worker keeps its slot until inference finishes. Late results
    # cannot mutate the caller's ranking or build up an unbounded work queue.
    if not _slot.acquire(timeout=max(0, deadline - monotonic())):
        raise RerankError("RERANKER_TIMEOUT")
    try:
        task = _pool.submit(_predict, settings.reranker_model_path or "", query, candidates, deadline)
    except Exception as exc:
        _slot.release()
        raise RerankError("RERANKER_UNAVAILABLE") from exc
    task.add_done_callback(lambda _: _slot.release())
    try:
        result = task.result(timeout=max(0, deadline - monotonic()))
    except TimeoutError as exc:
        raise RerankError("RERANKER_TIMEOUT") from exc
    except RerankError:
        raise
    except Exception as exc:
        raise RerankError("RERANKER_FAILED") from exc
    if monotonic() > deadline:
        raise RerankError("RERANKER_TIMEOUT")
    if result.scores.keys() != candidates.keys() or not all(map(math.isfinite, result.scores.values())):
        raise RerankError("RERANKER_INVALID_OUTPUT")
    return result
