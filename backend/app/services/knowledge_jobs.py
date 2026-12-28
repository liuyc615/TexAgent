"""Database records and queue handoff for knowledge indexing jobs."""
import hashlib
import json
from datetime import datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import KnowledgeChunk, KnowledgeDocument, KnowledgeJob, KnowledgeJobItem, KnowledgeVersion
from app.db.session import SessionLocal

SHANGHAI = ZoneInfo("Asia/Shanghai")


def fingerprint(row: KnowledgeVersion) -> str:
    values = {
        key: getattr(row, key)
        for key in (
            "title_snapshot", "category", "owner_id", "trust_level", "visibility", "allowed_roles",
            "product_id", "color_code", "valid_from", "valid_to", "body", "facts", "index_profile",
            "source_type", "source_import_id", "source_group", "source_ticket_id",
        )
    }
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def create_index_job(
    db: Session,
    document: KnowledgeDocument,
    version: KnowledgeVersion,
    profile: str,
    actor_id: str,
) -> KnowledgeJob:
    chunks = list(db.scalars(select(KnowledgeChunk).where(
        KnowledgeChunk.batch_id == document.batch_id, KnowledgeChunk.version_id == version.id,
    ).order_by(KnowledgeChunk.ordinal)))
    version.index_state = "queued"
    version.index_profile = profile
    version.prepared_hash = fingerprint(version)
    job_id = "KJ-" + uuid4().hex[:16]
    job = KnowledgeJob(
        batch_id=document.batch_id,
        id=job_id,
        document_id=document.id,
        version_id=version.id,
        job_type="embedding" if profile == "hybrid" else "keyword_index",
        status="queued",
        total_items=len(chunks) or 1,
        created_by=actor_id,
    )
    db.add(job)
    db.flush()
    for ordinal, chunk in enumerate(chunks or [None]):
        db.add(
            KnowledgeJobItem(
                batch_id=document.batch_id,
                id=f"{job_id}-{ordinal}",
                job_id=job_id,
                chunk_id=chunk.id if chunk else None,
            )
        )
    return job


def enqueue_job(batch_id: UUID, job_id: str) -> dict:
    """Queue after the caller commits; persist a visible failure if Redis is unavailable."""
    try:
        from app.tasks.knowledge import dispatch_job_task

        task = dispatch_job_task.delay(str(batch_id), job_id)
        return {"status": "queued", "task_id": task.id}
    except Exception as exc:
        now = datetime.now(SHANGHAI)
        with SessionLocal.begin() as db:
            job = db.get(KnowledgeJob, (batch_id, job_id), with_for_update=True)
            if job and job.status == "queued":
                job.status = "failed"
                job.error_code = type(exc).__name__
                job.error_message = str(exc)[:1000]
                job.finished_at = now
                version = db.get(KnowledgeVersion, (batch_id, job.version_id), with_for_update=True)
                if version:
                    version.index_state = "failed"
                items = db.scalars(select(KnowledgeJobItem).where(
                    KnowledgeJobItem.batch_id == batch_id,
                    KnowledgeJobItem.job_id == job_id,
                    KnowledgeJobItem.status == "queued",
                ))
                for item in items:
                    item.status = "failed"
                    item.error_code = type(exc).__name__
                    item.error_message = str(exc)[:1000]
                    item.finished_at = now
                job.failed_items = job.total_items
        return {"status": "failed", "error_code": type(exc).__name__, "error_message": str(exc)[:1000]}
