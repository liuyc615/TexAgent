"""Shared search for the conversation API and the Agent query node."""
import math
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, defer

from app.core.config import Settings
from app.db.models import DemoBatch, KnowledgeChunk, KnowledgeDocument, KnowledgeVersion
from app.services.embeddings import encode_texts
from app.services.knowledge_reranker import RerankError, rerank

RECALL_LIMIT = 20


def _normalize(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return (re.sub(r"(?<![a-z0-9-])jx(\d{3})(?![a-z0-9-])", r"jx-\1", normalized)
            .replace("幅宽", "门幅").replace("每平方米多少克", "克重"))


def _search_terms(text: str) -> set[str]:
    terms = set()
    for token in re.findall(r"[a-z0-9][a-z0-9-]*|[\u4e00-\u9fff]+", _normalize(text)):
        if re.fullmatch(r"[\u4e00-\u9fff]+", token):
            terms.update(token[i:i + 2] for i in range(max(1, len(token) - 1)))
        else:
            terms.add(token)
    return terms


@dataclass
class Candidate:
    version: KnowledgeVersion
    document: KnowledgeDocument
    lexical: float
    text: str
    chunk: KnowledgeChunk | None = None
    cosine: float | None = None
    rrf: float = 0.0
    rrf_rank: int | None = None
    rerank_score: float | None = None

    @property
    def ref(self) -> str:
        if self.chunk:
            return self.chunk.id
        return f"{self.document.id}@{self.version.version}"

    @property
    def chunk_id(self) -> str:
        return self.chunk.id if self.chunk else f"{self.ref}#0"

    @property
    def passage(self) -> str:
        section = self.chunk.section_path if self.chunk else ""
        return "\n".join(s for s in [self.document.title, section, self.text] if s)

    def metadata(self, rank: int, *, sources: bool = True) -> dict:
        return {
            "document_id": self.document.id, "version": self.version.version,
            "title": self.document.title, "chunk_id": self.chunk_id, "rank": rank,
            "reference": self.ref, "section_path": self.chunk.section_path if self.chunk else "",
            "start_char": self.chunk.start_char if self.chunk else 0,
            "end_char": self.chunk.end_char if self.chunk else len(self.text),
            **({"source_spans": self.chunk.source_spans if self.chunk else []} if sources else {}),
            "score": self.rrf if self.rrf_rank else self.cosine if self.cosine is not None else self.lexical,
            "score_type": "rrf" if self.rrf_rank else "cosine" if self.cosine is not None else "lexical_coverage",
            "rrf_rank": self.rrf_rank, "rerank_score": self.rerank_score,
        }


@dataclass
class SearchResult:
    top_k: int
    mode: str = "mock_keyword"
    rerank_status: str = "skipped"
    error: str | None = None
    fingerprint: str | None = None
    elapsed_ms: float = 0
    candidates: list[Candidate] = field(default_factory=list)
    min_lexical_score: float = 0.0

    @property
    def hits(self) -> list[Candidate]:
        return self.candidates[:self.top_k]

    def summary(self) -> dict:
        return {
            "search_mode": self.mode, "effective_top_k": self.top_k,
            "rerank_status": self.rerank_status, "degraded": self.error is not None,
            "reason_code": "DEGRADED" if self.error else None if self.hits else "NO_EVIDENCE",
        }

    def trace(self) -> dict:
        return {
            **self.summary(), "candidate_count": len(self.candidates),
            "min_lexical_score": self.min_lexical_score,
            "returned_count": len(self.hits), "rerank_ms": self.elapsed_ms,
            "reranker_fingerprint": self.fingerprint, "error_code": self.error,
            "candidates": [
                {**c.metadata(i, sources=False), "lexical_score": c.lexical, "cosine_score": c.cosine}
                for i, c in enumerate(self.candidates, 1)
            ],
        }


def _vector_scores(db: Session, batch: DemoBatch, rows: list[Candidate],
                   query: str, settings: Settings) -> str | None:
    if any((c.chunk or c.version).embedding_model != settings.embedding_model for c in rows):
        return "EMBEDDING_MODEL_MISMATCH"
    vectors = encode_texts([query], settings)
    if not vectors or len(vectors) != 1 or len(vectors[0]) != 512:
        return "EMBEDDING_UNAVAILABLE"
    vector = vectors[0]
    if not all(map(math.isfinite, vector)) or not any(vector):
        return "EMBEDDING_INVALID"
    # Exact distances on the same small, authorized set used for lexical ranking.
    # NULL and zero vectors invalidate the entire vector branch.
    try:
        with db.begin_nested():
            for model, imported in ((KnowledgeVersion, False), (KnowledgeChunk, True)):
                subset = [c for c in rows if bool(c.chunk) == imported]
                if not subset:
                    continue
                ids = [(c.chunk or c.version).id for c in subset]
                distance = model.embedding.cosine_distance(vector)
                stmt = select(model.id, distance).where(
                    model.batch_id == batch.id, model.id.in_(ids),
                )
                distances = dict(db.execute(stmt).all())
                if len(distances) != len(ids) or any(
                    value is None or not math.isfinite(value) for value in distances.values()
                ):
                    return "EMBEDDING_INCOMPLETE"
                for c, key in zip(subset, ids, strict=True):
                    c.cosine = 1.0 - float(distances[key])
    except SQLAlchemyError:
        return "VECTOR_QUERY_FAILED"
    return None


def _fuse(rows: list[Candidate], lexical: list[Candidate], limit: int, minimum: float = -1) -> list[Candidate]:
    # The two rankings share the same objects. Equal scores keep the initial
    # order by product specificity, document and version.
    vector = sorted((c for c in rows if c.cosine >= minimum), key=lambda c: c.cosine, reverse=True)
    for ranking in (lexical, vector):
        for rank, item in enumerate(ranking[:max(RECALL_LIMIT, limit)], 1):
            item.rrf += 1 / (60 + rank)
    merged = sorted((c for c in rows if c.rrf), key=lambda c: c.rrf, reverse=True)[:limit]
    for rank, item in enumerate(merged, 1):
        item.rrf_rank = rank
    return merged


def search(
    db: Session, batch: DemoBatch, query: str, product_id: str | None, settings: Settings,
    *, scope: Literal["public", "internal"] = "public", top_k: int | None = None,
    color_code: str | None = None, mode: Literal["auto", "keyword", "vector", "hybrid"] = "auto",
    min_cosine: float | None = None, min_lexical: float | None = None, unrestricted_filters: bool = False,
) -> SearchResult:
    """The caller authorizes the batch and scope. Each call searches one visibility only."""
    threshold = getattr(batch, "policy", {}).get("knowledge_min_lexical_score", settings.knowledge_min_lexical_score)
    if min_cosine is None:
        min_cosine = settings.knowledge_min_cosine
    if min_lexical is not None:
        threshold = min_lexical
    result = SearchResult(settings.knowledge_top_k if top_k is None else top_k,
                          min_lexical_score=threshold)
    clock = getattr(batch, "clock_now", batch.initial_time)
    # Keep the full version body off the wire for documents with many chunks.
    stmt = select(
        KnowledgeVersion, KnowledgeDocument, KnowledgeChunk,
        func.coalesce(KnowledgeChunk.text, KnowledgeVersion.body),
    ).options(
        defer(KnowledgeVersion.body), defer(KnowledgeChunk.text), defer(KnowledgeChunk.source_spans),
        defer(KnowledgeVersion.embedding), defer(KnowledgeChunk.embedding),
    ).join(
        KnowledgeDocument,
        (KnowledgeDocument.batch_id == KnowledgeVersion.batch_id)
        & (KnowledgeDocument.id == KnowledgeVersion.document_id),
    ).outerjoin(
        KnowledgeChunk,
        (KnowledgeChunk.batch_id == KnowledgeVersion.batch_id)
        & (KnowledgeChunk.version_id == KnowledgeVersion.id),
    ).where(
        KnowledgeDocument.trash.is_(None),
        KnowledgeVersion.batch_id == batch.id, KnowledgeVersion.status == "published",
        KnowledgeVersion.visibility == scope, KnowledgeVersion.valid_from <= clock,
        KnowledgeVersion.valid_to.is_(None) | (KnowledgeVersion.valid_to >= clock),
    ).order_by(
        KnowledgeVersion.product_id.is_(None), KnowledgeDocument.id, KnowledgeVersion.version.desc(),
        KnowledgeChunk.ordinal,
    )
    # Independent tests can cover all products. Conversation searches keep strict entity scope.
    if product_id or not unrestricted_filters:
        stmt = stmt.where(KnowledgeVersion.product_id.is_(None) | (KnowledgeVersion.product_id == product_id))
    if color_code or not unrestricted_filters:
        stmt = stmt.where(
            KnowledgeChunk.color_code.is_(None) | (KnowledgeChunk.color_code == color_code),
            KnowledgeVersion.color_code.is_(None) | (KnowledgeVersion.color_code == color_code),
        )
    if scope == "internal":
        stmt = stmt.where(KnowledgeVersion.allowed_roles.contains(["agent"]))
    terms = _search_terms(query)
    rows = []
    for version, doc, chunk, passage in db.execute(stmt).all():
        candidate = Candidate(version, doc, 0, passage, chunk)
        text = _normalize(candidate.passage)
        candidate.lexical = sum(term in text for term in terms) / max(1, len(terms))
        rows.append(candidate)
    # Bigram coverage admits incidental overlap in long, mixed-intent prompts.
    # Require a modest fraction of query terms before keyword retrieval can
    # present a passage as evidence. Hybrid vector ranking retains its own branch.
    lexical = sorted((c for c in rows if c.lexical > 0 and c.lexical >= threshold),
                     key=lambda c: c.lexical, reverse=True)
    result.candidates = lexical[:RECALL_LIMIT]
    if mode == "auto" and settings.embedding_mode == "local":
        mode = settings.retrieval_mode
    if mode == "keyword" or (mode == "auto" and settings.embedding_mode != "local"):
        if mode == "keyword":
            result.mode = "keyword"
        return result
    if not rows:
        result.mode = "hybrid" if mode == "auto" else mode
        return result
    result.error = (_vector_scores(db, batch, rows, query, settings)
                    if settings.embedding_mode == "local" else "EMBEDDING_UNAVAILABLE")
    if result.error:
        for candidate in rows:
            candidate.cosine = None
        if mode == "vector":
            result.candidates = []
        return result
    if mode == "vector":
        result.mode = "vector"
        result.candidates = sorted((c for c in rows if c.cosine >= min_cosine),
                                   key=lambda c: c.cosine, reverse=True)[:RECALL_LIMIT]
        return result
    result.mode = "hybrid"
    result.candidates = _fuse(rows, lexical, settings.reranker_top_n, min_cosine)
    if settings.reranker_mode != "local" or len(result.candidates) < 2:
        return result
    started = time.monotonic()
    pairs = {c.chunk_id: c.passage for c in result.candidates}
    try:
        ranking = rerank(query, pairs, settings)
    except RerankError as exc:
        result.rerank_status = "fallback"
        result.error = str(exc)
    else:
        result.fingerprint = ranking.fingerprint
        for item in result.candidates:
            item.rerank_score = ranking.scores[item.chunk_id]
        result.candidates.sort(key=lambda c: c.rerank_score, reverse=True)
        result.rerank_status = "applied"
    finally:
        result.elapsed_ms = round((time.monotonic() - started) * 1000, 2)
    return result
