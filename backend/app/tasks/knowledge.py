"""Celery tasks for concurrent, independently retryable knowledge indexing."""
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from celery import chord
from sqlalchemy import select

from app.celery_app import celery_app
from app.db.models import KnowledgeChunk, KnowledgeDocument, KnowledgeJob, KnowledgeJobItem, KnowledgeVersion
from app.db.session import SessionLocal
from app.services.knowledge_index import prepare_chunks
from app.core.config import get_settings
from app.services.model_library import resolve_models

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _now() -> datetime:
    return datetime.now(SHANGHAI)


@celery_app.task(bind=True, name="app.tasks.knowledge.embed_chunk", acks_late=True, max_retries=2)
def embed_chunk(self, batch_id: str, job_id: str, item_id: str) -> dict:
    """Index one chunk per worker task so independent chunks write concurrently."""
    batch_uuid = UUID(batch_id)
    try:
        with SessionLocal.begin() as db:
            item = db.get(KnowledgeJobItem, (batch_uuid, item_id), with_for_update=True)
            job = db.get(KnowledgeJob, (batch_uuid, job_id), with_for_update=True)
            if not item or not job:
                return {"status": "skipped", "item_id": item_id}
            if item.status == "succeeded":
                return {"status": "succeeded", "item_id": item_id}
            if item.status == "failed":
                return {"status": "failed", "item_id": item_id}
            version = db.get(KnowledgeVersion, (batch_uuid, job.version_id))
            if not version:
                raise ValueError("KNOWLEDGE_JOB_TARGET_NOT_FOUND")
            item.status = "running"
            item.attempt += 1
            item.started_at = item.started_at or _now()
            profile, title, version_id = version.index_profile, version.title_snapshot or "", version.id
            chunk_id = item.chunk_id
            job.status = "running"
            job.started_at = job.started_at or _now()

        # Run the model outside a job-row lock so worker concurrency is real.
        vector = model_name = None
        if profile == "hybrid":
            with SessionLocal() as db:
                if chunk_id:
                    target = db.get(KnowledgeChunk, (batch_uuid, chunk_id))
                    if not target:
                        raise ValueError("KNOWLEDGE_CHUNK_NOT_FOUND")
                else:
                    target = db.get(KnowledgeVersion, (batch_uuid, version_id))
                    if not target:
                        raise ValueError("KNOWLEDGE_JOB_TARGET_NOT_FOUND")
                prepare_chunks([target], title, resolve_models(db, batch_uuid, get_settings()))
                vector = target.embedding
                model_name = target.embedding_model

        with SessionLocal.begin() as db:
            item = db.get(KnowledgeJobItem, (batch_uuid, item_id), with_for_update=True)
            if not item or item.status == "succeeded":
                return {"status": "succeeded", "item_id": item_id}
            job = db.get(KnowledgeJob, (batch_uuid, job_id), with_for_update=True)
            version = db.get(KnowledgeVersion, (batch_uuid, version_id), with_for_update=True)
            if not job or not version:
                raise ValueError("KNOWLEDGE_JOB_TARGET_NOT_FOUND")
            if vector is not None:
                if chunk_id:
                    target = db.get(KnowledgeChunk, (batch_uuid, chunk_id), with_for_update=True)
                    if not target:
                        raise ValueError("KNOWLEDGE_CHUNK_NOT_FOUND")
                else:
                    target = version
                target.embedding = vector
                target.embedding_model = model_name
            item.status = "succeeded"
            item.error_code = item.error_message = None
            item.finished_at = _now()
            job.attempt += 1
            job.completed_items += 1
        return {"status": "succeeded", "item_id": item_id}
    except Exception as exc:
        retryable = isinstance(exc, (RuntimeError, OSError))
        if retryable and self.request.retries < self.max_retries:
            with SessionLocal.begin() as db:
                item = db.get(KnowledgeJobItem, (batch_uuid, item_id), with_for_update=True)
                if item and item.status != "succeeded":
                    item.status = "queued"
                    item.error_code = type(exc).__name__
                    item.error_message = str(exc)[:1000]
            raise self.retry(exc=exc, countdown=2 ** (self.request.retries + 1))

        with SessionLocal.begin() as db:
            item = db.get(KnowledgeJobItem, (batch_uuid, item_id), with_for_update=True)
            job = db.get(KnowledgeJob, (batch_uuid, job_id), with_for_update=True)
            if item and item.status not in {"succeeded", "failed"}:
                item.status = "failed"
                item.error_code = type(exc).__name__
                item.error_message = str(exc)[:1000]
                item.finished_at = _now()
                if job:
                    job.failed_items += 1
                    job.error_code = item.error_code
                    job.error_message = item.error_message
        return {"status": "failed", "item_id": item_id}


@celery_app.task(name="app.tasks.knowledge.finalize_job")
def finalize_job(results: list[dict], batch_id: str, job_id: str) -> dict:
    with SessionLocal.begin() as db:
        batch_uuid = UUID(batch_id)
        job = db.get(KnowledgeJob, (batch_uuid, job_id), with_for_update=True)
        if job and (job.status == "ready" or job.failed_items + job.completed_items != job.total_items):
            return {"status": job.status, "job_id": job_id}
        document = db.get(KnowledgeDocument, (batch_uuid, job.document_id), with_for_update=True) if job else None
        if not job:
            return {"status": "missing", "job_id": job_id}
        version = db.get(KnowledgeVersion, (batch_uuid, job.version_id), with_for_update=True)
        if job.failed_items:
            job.status = "partial" if job.completed_items else "failed"
            if version:
                version.index_state = job.status
        else:
            job.status = "ready"
            if version:
                version.index_state = "ready"
                if version.source_type == "file" and version.status == "draft":
                    latest = db.scalar(select(KnowledgeVersion.id).where(
                        KnowledgeVersion.batch_id == batch_uuid, KnowledgeVersion.document_id == version.document_id
                    ).order_by(KnowledgeVersion.version.desc()).limit(1))
                    if latest != version.id:
                        job.finished_at = _now()
                        return {"status": "superseded", "job_id": job_id}
                    previous = db.scalar(select(KnowledgeVersion).where(
                        KnowledgeVersion.batch_id == batch_uuid,
                        KnowledgeVersion.document_id == version.document_id,
                        KnowledgeVersion.status == "published",
                    ).with_for_update())
                    if previous:
                        previous.status = "disabled"
                        db.flush()
                    version.status = "published"
                    version.published_by = version.owner_id
                    version.published_at = _now()
                    if document:
                        document.title = version.title_snapshot or document.title
                        document.row_version += 1
        job.finished_at = _now()
        return {"status": job.status, "job_id": job_id, "results": len(results)}


def dispatch_job(batch_id: UUID, job_id: str) -> dict:
    with SessionLocal() as db:
        job = db.get(KnowledgeJob, (batch_id, job_id))
        if not job:
            raise ValueError("KNOWLEDGE_JOB_NOT_FOUND")
        items = db.scalars(
            select(KnowledgeJobItem)
            .where(KnowledgeJobItem.batch_id == batch_id, KnowledgeJobItem.job_id == job_id)
            .order_by(KnowledgeJobItem.id)
        ).all()

    signatures = [embed_chunk.s(str(batch_id), job_id, item.id) for item in items]
    if not signatures:
        return finalize_job([], str(batch_id), job_id)
    result = chord(signatures)(finalize_job.s(str(batch_id), job_id))
    return {"status": "queued", "job_id": job_id, "task_id": result.id}


@celery_app.task(name="app.tasks.knowledge.dispatch_job")
def dispatch_job_task(batch_id: str, job_id: str) -> dict:
    return dispatch_job(UUID(batch_id), job_id)
