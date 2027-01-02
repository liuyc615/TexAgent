import logging
import math
from decimal import Decimal
from uuid import uuid4

import httpx
from app.services import model_budget
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def local_encoder(directory=None) -> Any | None:
    settings = get_settings()
    if not directory and (settings.embedding_mode != "local" or not settings.embedding_model_path):
        return None
    model_path = Path(directory or settings.embedding_model_path)
    if not model_path.is_absolute():
        model_path = Path(__file__).resolve().parents[3] / model_path
    if not model_path.is_dir():
        logger.warning("local embedding model path does not exist, keyword fallback enabled", extra={"model_path": str(model_path)})
        return None
    if (model_path / "model.onnx").is_file():
        try:
            return _OnnxEncoder(model_path)
        except Exception:
            logger.exception("local ONNX embedding model could not be loaded")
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
            local_files_only=True,
        )
    except Exception:
        logger.exception("local embedding model could not be loaded")
        return None


class _OnnxEncoder:
    """CPU-only CLS encoder for BGE models exported from SentenceTransformers."""

    def __init__(self, directory: Path):
        import onnxruntime as ort
        from transformers import BertTokenizer

        self.tokenizer = BertTokenizer.from_pretrained(str(directory), local_files_only=True)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(
            str(directory / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )

    def encode(self, texts: list[str], **kwargs) -> list[list[float]]:
        import numpy as np

        encoded = self.tokenizer(
            texts, padding=True, truncation=True, max_length=512, return_tensors="np"
        )
        feed = {
            item.name: np.asarray(encoded[item.name], dtype=np.int64)
            for item in self.session.get_inputs()
        }
        hidden = self.session.run(None, feed)[0]
        vectors = hidden[:, 0, :]
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.isfinite(vectors).all() or not np.all(norms > 0):
            raise ValueError("Invalid ONNX embedding output")
        return (vectors / norms).astype(np.float32).tolist()


def encode_texts(texts: list[str], settings=None) -> list[list[float]] | None:
    if settings and settings.embedding_mode != "local":
        return None
    if settings and settings.embedding_endpoint:
        key = settings.embedding_key.get_secret_value()
        try:
            result = []
            with httpx.Client(timeout=60, trust_env=False) as client:
                for i in range(0, len(texts), 16):
                    part = texts[i:i+16]
                    body = {"model": settings.embedding_request_model, "input": part}
                    headers = {}
                    if key:
                        # Reserve per request before sending any text to a paid endpoint.
                        run = "EMB-" + uuid4().hex
                        upper = sum(len(t.encode()) + 16 for t in part) * settings.embedding_price / Decimal(1_000_000)
                        if upper > settings.embedding_limit:
                            return None
                        _, error = model_budget.reserve(run, settings.embedding_limit, settings.embedding_rolling)
                        if error:
                            return None
                        headers["Authorization"] = "Bearer " + key
                        body["dimensions"] = 512
                    response = client.post(settings.embedding_endpoint + "/embeddings", headers=headers, json=body)
                    payload = response.raise_for_status().json()
                    if key:
                        tokens = (payload.get("usage") or {}).get("prompt_tokens")
                        if type(tokens) is int and tokens > 0:
                            cost = tokens * settings.embedding_price / Decimal(1_000_000)
                            model_budget.finalize(run, [{"attempted": True, "estimated_cost_cny": cost}])
                    data = sorted(payload["data"], key=lambda row: row["index"])
                    if [row["index"] for row in data] != list(range(len(part))):
                        return None
                    for row in data:
                        v = list(map(float, row["embedding"]))
                        if len(v) != 512 or not all(map(math.isfinite, v)) or not any(v):
                            return None
                        result.append(v)
            return result
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            return None
    encoder = local_encoder(settings.embedding_model_path) if settings else local_encoder()
    if encoder is None:
        return None
    try:
        vectors = encoder.encode(texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)
        result = [[float(value) for value in vector] for vector in vectors]
        if any(len(vector) != 512 or not all(map(math.isfinite, vector)) or not any(vector) for vector in result):
            raise ValueError("BGE-small-zh-v1.5 must return 512-dimensional vectors")
        return result
    except Exception:
        logger.exception("local embedding encode failed, keyword fallback enabled")
        return None
