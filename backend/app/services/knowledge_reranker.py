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


class _OnnxRanker:
    """Local single-logit sequence classifier, with bounded CPU and batch sizes."""
    def __init__(self, path: Path, threads: int):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        self.session = ort.InferenceSession(str(path / "model_int8.onnx"), options,
                                            providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.no_truncation()
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")

    def predict_pairs(self, pairs, deadline):
        import numpy as np

        scores = []
        for offset in range(0, len(pairs), 4):
            if monotonic() >= deadline:
                raise RerankError("RERANKER_TIMEOUT")
            encoded = self.tokenizer.encode_batch(pairs[offset:offset + 4])
            if any(len(item.ids) > 512 for item in encoded):
                raise RerankError("RERANKER_INPUT_TOO_LONG")
            arrays = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
            feed = {arg.name: np.asarray([getattr(item, arrays[arg.name]) for item in encoded], dtype=np.int64)
                    for arg in self.session.get_inputs()}
            logits = self.session.run(None, feed)[0].reshape(-1)
            if not np.isfinite(logits).all():
                raise RerankError("RERANKER_INVALID_OUTPUT")
            scores.extend(1 / (1 + np.exp(-np.clip(logits, -80, 80))))
        return scores


def model_directory(directory: str) -> Path:
    path = Path(directory)
    return path if path.is_absolute() else Path(__file__).resolve().parents[3] / path


def configured(settings: Settings) -> bool:
    if settings.embedding_mode != "local" or settings.reranker_mode != "local" or not settings.reranker_model_path:
        return False
    path = model_directory(settings.reranker_model_path)
    return ((path / "model_int8.onnx").is_file() and (path / "tokenizer.json").is_file()
            or (path / "config.json").is_file() and any(path.glob("*.safetensors")))


@lru_cache(maxsize=1)
def _load(directory: str, threads: int) -> tuple[Any, str]:
    path = model_directory(directory)
    if not directory or not path.is_dir():
        raise RerankError("RERANKER_UNAVAILABLE")
    try:
        if (path / "model_int8.onnx").is_file():
            model = _OnnxRanker(path, threads)
        else:
            from sentence_transformers import CrossEncoder
            model = CrossEncoder(str(path), device="cpu", local_files_only=True)
        # Compute once when loading the model, never during subsequent queries.
        digest = hashlib.sha256(b"knowledge-crossencoder-v1")
        for file in sorted(path.iterdir()):
            if file.suffix in {".onnx", ".json", ".safetensors", ".bin", ".model", ".txt"} and file.is_file():
                digest.update(file.name.encode())
                with file.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
        return model, digest.hexdigest()
    except Exception as exc:
        raise RerankError("RERANKER_UNAVAILABLE") from exc


def _predict(directory: str, query: str, candidates: dict[str, str], deadline: float,
             threads: int) -> Ranking:
    model, fingerprint = _load(directory, threads)
    pairs = [(query, text) for text in candidates.values()]
    if isinstance(model, _OnnxRanker):
        values = model.predict_pairs(pairs, deadline)
    else:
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
        task = _pool.submit(_predict, settings.reranker_model_path or "", query, candidates,
                            deadline, settings.reranker_threads)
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
