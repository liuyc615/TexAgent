"""Manager review operations. A document lock serializes changes to all its versions."""
from datetime import datetime
import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import desc, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.services.model_library import resolve_models
from app.core.timezone import SHANGHAI
from app.db.models import (
    AuditLog, IdempotencyRecord, KnowledgeCitation, KnowledgeChunk, KnowledgeDocument as Document,
    KnowledgeVersion as Version, Product, User,
)
from app.db.session import get_db
from app.dependencies.auth import Actor, require
from app.schemas import (
    DisableAction, KnowledgeBulkAction, KnowledgeDocumentCreate, KnowledgeVersionChange, KnowledgeVersionCreate,
    PrepareAction, PublishAction,
)
from app.db.models import KnowledgeJob, KnowledgeJobItem
from app.services.knowledge_index import prepare_chunks
from app.services.knowledge_jobs import create_index_job, enqueue_job, fingerprint
from app.services.specifications import extract

router = APIRouter(prefix="/batches/{batch_id}/knowledge/documents", tags=["Knowledge review"])
jobs_router = APIRouter(prefix="/batches/{batch_id}/knowledge/jobs", tags=["Knowledge jobs"])
Manager = Annotated[Actor, Depends(require("knowledge:publish"))]
Database = Annotated[Session, Depends(get_db)]
Key = Annotated[str | None, Header(alias="Idempotency-Key")]


def fail(code, message, status=409):
    raise HTTPException(status, {"code": code, "message": message})


def metadata(doc, row):
    return dict(proposed_facts=extract(row.body) if row.status == "draft" and row.product_id else {},
                title=row.title_snapshot or doc.title, row_version=doc.row_version,
                valid_from=row.valid_from, valid_to=row.valid_to, owner_id=row.owner_id,
                product_id=row.product_id, color_code=row.color_code, category=row.category,
                trust_level=row.trust_level, allowed_roles=row.allowed_roles, facts=row.facts,
                source_type=row.source_type, prepared_hash=row.prepared_hash,
                index_state=row.index_state, index_profile=row.index_profile,
                published_at=row.published_at, published_by=row.published_by)


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def begin(db, actor, action, body, key, *target):
    from app.db.models import DemoBatch
    db.execute(select(DemoBatch.id).where(DemoBatch.id == actor.batch.id).with_for_update(read=True))
    if body is None:
        if key:
            fail("INVALID_ACTION", "请提供审核请求体", 422)
        return None, None
    if key != body.action_id:
        fail("INVALID_ACTION", "请提供与操作编号一致的 Idempotency-Key", 422)
    operation = f"{action}:{actor.batch.id}:{actor.account.id}"
    signature = digest([target, body.model_dump(mode="json")])
    created = db.scalar(insert(IdempotencyRecord).values(
        operation=operation, key=key, request_hash=signature, resource_id="pending",
    ).on_conflict_do_nothing(index_elements=["operation", "key"]).returning(IdempotencyRecord.id))
    rec = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.operation == operation, IdempotencyRecord.key == key))
    if created:
        return rec, None
    if rec.request_hash != signature:
        fail("ACTION_ID_REUSED", "操作编号已用于其他请求")
    audit = db.get(AuditLog, UUID(rec.resource_id))
    return rec, {**audit.details["result_snapshot"], "duplicate": True}


def finish(db, actor, doc, row, action, rec, reason=None, **extra):
    result = dict(document_id=doc.id, version=row.version, status=row.status, row_version=doc.row_version,
                  index_state=row.index_state, prepared_hash=row.prepared_hash, duplicate=False, **extra)
    audit = AuditLog(id=uuid4(), batch_id=doc.batch_id, actor_id=actor.user.id, actor_role=actor.user.role,
                     action_id=rec.key if rec else str(uuid4()), action_type=action, resource_type="knowledge",
                     resource_id=row.id, result="succeeded", details={
                         "visibility": row.visibility, "reason": reason, "result_snapshot": result,
                     })
    db.add(audit)
    if rec:
        rec.resource_id = str(audit.id)
    db.commit()
    return result


def lock(db, batch_id, document_id, body, version=None, *, trashed=False):
    doc = db.get(Document, (batch_id, document_id), with_for_update=True, populate_existing=True)
    if not doc:
        fail("NOT_FOUND", "未找到文档", 404)
    if bool(doc.trash) != trashed:
        fail("TRASH_CONFLICT", "文档已移入回收站或已恢复，请刷新列表")
    if body and doc.row_version != body.expected_row_version:
        fail("KNOWLEDGE_VERSION_CONFLICT", "文档已变更，请刷新后复核")
    rows = list(db.scalars(select(Version).where(
        Version.batch_id == batch_id, Version.document_id == document_id,
    ).order_by(Version.version.desc()).with_for_update().execution_options(populate_existing=True)))
    if not rows or (version is not None and rows[0].version != version):
        fail("STALE_VERSION", "仅可修改最新草稿")
    return doc, rows


def fill(db, actor, row, body):
    title = body.title.strip()
    start = body.valid_from or actor.batch.clock_now
    end = body.valid_to
    if not title or not body.body.strip() or not body.category.strip():
        fail("INVALID_CONTENT", "标题、分类和正文不能为空", 422)
    if not start.tzinfo or (end and (not end.tzinfo or end < start)):
        fail("INVALID_RANGE", "请核对时区与生效区间", 422)
    if body.product_id and not db.get(Product, (actor.batch.id, body.product_id)):
        fail("INVALID_PRODUCT", "当前批次无此型号", 422)
    if body.color_code and not body.product_id:
        fail("INVALID_SCOPE", "限定色号时请指定型号", 422)
    owner = db.get(User, (actor.batch.id, body.owner_id or actor.user.id))
    if not owner or not owner.active:
        fail("INVALID_OWNER", "负责人不可用", 422)
    if body.visibility == "public" and (body.trust_level == "reference" or body.category == "case"):
        fail("INTERNAL_ONLY", "参考资料与历史案例仅供内部使用")
    row.title_snapshot, row.category, row.owner_id = title, body.category.strip(), owner.id
    row.body, row.trust_level = body.body.strip(), body.trust_level
    row.product_id, row.color_code = body.product_id, body.color_code
    row.visibility, row.allowed_roles = body.visibility, sorted(set(body.allowed_roles) | {"manager"})
    row.valid_from, row.valid_to = start, end
    row.index_state, row.prepared_hash, row.index_profile = "pending", None, None
    row.embedding, row.embedding_model, row.facts = None, None, {}


@router.post("", status_code=201, summary="创建并启用知识文档")
def create(batch_id: UUID, body: KnowledgeDocumentCreate, actor: Manager, db: Database, key: Key = None):
    rec, prior = begin(db, actor, "knowledge_create", body, key)
    if prior:
        return prior
    doc = Document(batch_id=batch_id, id="KM-" + uuid4().hex[:12], title=body.title.strip(), row_version=1,
                   created_by=actor.user.id, tags=body.tags)
    row = Version(batch_id=batch_id, document_id=doc.id, version=1, id=doc.id+"@1",
                  status="published", source_type="manual")
    fill(db, actor, row, body)
    doc.tags = list(dict.fromkeys(t.strip() for t in body.tags if t.strip()))
    doc.title = row.title_snapshot
    try:
        index_inline(db, doc, row, "hybrid" if resolve_models(db, batch_id, get_settings()).embedding_mode == "local" else "keyword")
    except RuntimeError as exc:
        fail("INDEX_NOT_READY", str(exc))
    row.published_by, row.published_at = actor.user.id, actor.batch.clock_now
    db.add(doc)
    db.flush()
    db.add(row)
    return finish(db, actor, doc, row, "knowledge_created", rec)


@router.post("/{document_id}/versions", status_code=201, summary="从指定知识版本创建新版草稿")
def revise(batch_id: UUID, document_id: str, body: KnowledgeVersionCreate, actor: Manager,
           db: Database, key: Key = None):
    rec, prior = begin(db, actor, "knowledge_revise", body, key, document_id)
    if prior:
        return prior
    doc, rows = lock(db, batch_id, document_id, body, body.base_version)
    if rows[0].status == "draft" or rows[0].source_type == "ticket":
        fail("INVALID_BASE", "请核对基准版本，工单经验请从工单重新提交")
    number = body.base_version + 1
    row = Version(batch_id=batch_id, document_id=doc.id, version=number, id=f"{doc.id}@{number}",
                  status="draft", source_type="manual")
    fill(db, actor, row, body)
    doc.tags = body.tags
    db.add(row)
    doc.row_version += 1
    return finish(db, actor, doc, row, "knowledge_version_created", rec)


@router.patch("/{document_id}/versions/{version}", summary="更新知识文档与索引")
def edit(batch_id: UUID, document_id: str, version: int, body: KnowledgeVersionChange,
         actor: Manager, db: Database, key: Key = None):
    rec, prior = begin(db, actor, "knowledge_edit", body, key, document_id, version)
    if prior:
        return prior
    doc, rows = lock(db, batch_id, document_id, body, version)
    row = rows[0]
    if row.source_type != "manual" or row.status != "published":
        fail("INVALID_DRAFT", "仅可编辑人工维护的知识文档")
    fill(db, actor, row, body)
    doc.tags = list(dict.fromkeys(t.strip() for t in body.tags if t.strip()))
    doc.title = row.title_snapshot
    try:
        index_inline(db, doc, row, "hybrid" if resolve_models(db, batch_id, get_settings()).embedding_mode == "local" else "keyword")
    except RuntimeError as exc:
        fail("INDEX_NOT_READY", str(exc))
    row.status = "published"
    row.published_by, row.published_at = actor.user.id, actor.batch.clock_now
    doc.row_version += 1
    return finish(db, actor, doc, row, "knowledge_updated", rec)


def index(db, doc, row, profile, actor_id: str):
    if profile == "keyword":
        return index_inline(db, doc, row, profile), None
    job = create_index_job(db, doc, row, profile, actor_id)
    return job.total_items, job.id


def index_inline(db, doc, row, profile):
    chunks = list(db.scalars(select(KnowledgeChunk).where(
        KnowledgeChunk.batch_id == doc.batch_id, KnowledgeChunk.version_id == row.id,
    ).order_by(KnowledgeChunk.ordinal)))
    if profile == "hybrid":
        prepare_chunks(chunks or [row], row.title_snapshot or doc.title, resolve_models(db, doc.batch_id, get_settings()))
    row.index_state, row.index_profile = "ready", profile
    row.prepared_hash = fingerprint(row)
    return len(chunks) or 1


def scope(row, visibility):
    if visibility == "public" and (row.source_type == "ticket" or row.trust_level == "reference"
                                    or row.category == "case"):
        fail("INTERNAL_ONLY", "工单经验和参考资料仅供内部使用")
    if visibility:
        row.visibility = visibility


@router.post("/{document_id}/versions/{version}:prepare", summary="核对草稿并准备索引")
def prepare(batch_id: UUID, document_id: str, version: int, body: PrepareAction,
            actor: Manager, db: Database, key: Key = None):
    rec, prior = begin(db, actor, "knowledge_prepare", body, key, document_id, version)
    if prior:
        return prior
    doc, rows = lock(db, batch_id, document_id, body, version)
    row = rows[0]
    if row.status != "draft":
        fail("INVALID_DRAFT", "只能准备草稿")
    profile = body.profile or ("hybrid" if resolve_models(db, batch_id, get_settings()).embedding_mode == "local" else "keyword")
    if profile == "hybrid" and resolve_models(db, batch_id, get_settings()).embedding_mode != "local":
        fail("INDEX_NOT_READY", "未开启本地向量索引")
    proposed = extract(row.body)
    if body.approved_fields:
        if (not row.product_id or row.source_type == "ticket" or row.trust_level == "reference"
                or not set(body.approved_fields) <= proposed.keys()):
            fail("INVALID_FACTS", "请逐项核对产品、事实与原文范围", 422)
        chunks = list(db.scalars(select(KnowledgeChunk).where(
            KnowledgeChunk.batch_id == batch_id, KnowledgeChunk.version_id == row.id)))
        for field in body.approved_fields:
            start, end = proposed[field]["span"]
            if chunks and not any(c.start_char <= start < end <= c.end_char
                                  and c.text[start-c.start_char:end-c.start_char] == proposed[field]["quote"]
                                  for c in chunks):
                fail("FACT_OUTSIDE_CHUNK", "核准字段未完整落在同一片段内", 422)
    scope(row, body.visibility)
    row.facts = {k: proposed[k] for k in body.approved_fields}
    if row.facts:
        row.trust_level = "authoritative"
    try:
        count, job_id = index(db, doc, row, profile, actor.user.id)
    except RuntimeError as exc:
        fail("INDEX_NOT_READY", str(exc))
    doc.row_version += 1
    published = next((v.version for v in rows if v.status == "published"), None)
    result = finish(db, actor, doc, row, "knowledge_index_prepared", rec, index_profile=profile,
                    chunk_count=count, expected_published_version=published,
                    job_id=job_id, job_status="queued")
    dispatch = enqueue_job(batch_id, job_id) if job_id else {"status": "ready"}
    result["job_status"] = dispatch["status"]
    result["job_error"] = dispatch.get("error_message")
    if rec:
        audit = db.get(AuditLog, UUID(rec.resource_id))
        if audit:
            audit.details = {**audit.details, "result_snapshot": result}
            db.commit()
    return result


@router.post("/{document_id}/versions/{version}:publish", summary="审核并原子替换生效版本")
def publish(batch_id: UUID, document_id: str, version: int, actor: Manager, db: Database,
            body: PublishAction | None = None, key: Key = None,
            visibility: Literal["public", "internal"] | None = None):
    rec, prior = begin(db, actor, "knowledge_publish", body, key, document_id, version, visibility)
    if prior:
        return prior
    doc, rows = lock(db, batch_id, document_id, body, version)
    row = rows[0]
    now = actor.batch.clock_now
    if row.status != "draft" or row.valid_from > now or (row.valid_to and row.valid_to < now):
        fail("INVALID_VERSION", "只能发布有效期内的草稿")
    previous = next((v for v in rows if v.status == "published"), None)
    old = previous.version if previous else None
    hybrid = resolve_models(db, batch_id, get_settings()).embedding_mode == "local"
    if body:
        if (visibility or row.index_state != "ready" or body.expected_published_version != old
                or body.prepared_hash != row.prepared_hash or row.prepared_hash != fingerprint(row)
                or (hybrid and row.index_profile != "hybrid")):
            fail("STALE_PREPARATION", "准备结果或在用版本已变化，请重新准备")
    elif row.source_type == "manual" or row.prepared_hash:
        fail("REVIEW_REQUIRED", "请提交准备摘要和审核说明")
    else:
        # Legacy clients can publish untouched template/import/ticket drafts in one transaction.
        try:
            index_inline(db, doc, row, "hybrid" if hybrid else "keyword")
        except RuntimeError as exc:
            fail("INDEX_NOT_READY", str(exc))
        scope(row, visibility)
        row.prepared_hash = fingerprint(row)
    if previous:
        previous.status = "disabled"
        db.flush()
    row.status, row.published_by, row.published_at = "published", actor.user.id, now
    doc.title = row.title_snapshot or doc.title
    doc.row_version += 1
    return finish(db, actor, doc, row, "knowledge_published", rec, body.reason if body else None,
                  disabled_version=old, published_version=version)


@router.post("/{document_id}/versions/{version}:disable", summary="停用知识版本")
def disable(batch_id: UUID, document_id: str, version: int, actor: Manager, db: Database,
            body: DisableAction | None = None, key: Key = None):
    rec, prior = begin(db, actor, "knowledge_disable", body, key, document_id, version)
    if prior:
        return prior
    doc, rows = lock(db, batch_id, document_id, body)
    row = next((r for r in rows if r.version == version), None)
    if not row or row.status != "published":
        fail("INVALID_VERSION", "只能停用已发布的知识版本")
    if not body and row.source_type == "manual":
        fail("REVIEW_REQUIRED", "请填写停用原因")
    row.status = "disabled"
    doc.row_version += 1
    return finish(db, actor, doc, row, "knowledge_disabled", rec, body.reason if body else None)


def cited_documents(batch_id):
    return select(Version.document_id).join(KnowledgeCitation,
        (KnowledgeCitation.batch_id == Version.batch_id) & (KnowledgeCitation.version_id == Version.id)
    ).where(Version.batch_id == batch_id)


@router.get("/trash/items", summary="查看知识回收站")
def trash_items(batch_id: UUID, actor: Manager, db: Database):
    latest = select(Version.version).where(
        Version.batch_id == Document.batch_id, Version.document_id == Document.id
    ).order_by(Version.version.desc()).limit(1).scalar_subquery()
    rows = db.execute(select(Document, latest, Document.id.in_(cited_documents(batch_id))).where(
        Document.batch_id == batch_id, Document.trash.is_not(None)
    ).order_by(Document.updated_at.desc(), Document.id))
    return {"items": [dict(document_id=doc.id, title=doc.title, version=number,
                           row_version=doc.row_version, cited=cited, **doc.trash)
                      for doc, number, cited in rows]}


def change_trash(db, actor, doc, rows, op, reason):
    if op == "delete":
        active_job = db.scalar(select(KnowledgeJob.id).where(
            KnowledgeJob.batch_id == doc.batch_id, KnowledgeJob.document_id == doc.id,
            KnowledgeJob.status.in_(["queued", "running"])))
        if active_job or any(v.index_state in ("queued", "running") for v in rows):
            fail("INDEX_BUSY", f"《{doc.title}》仍在建立索引，请等待完成后再删除")
        published = next((v for v in rows if v.status == "published"), None)
        doc.trash = dict(deleted_at=datetime.now(SHANGHAI).isoformat(), deleted_by=actor.user.id,
                         operator=actor.user.display_name, reason=reason,
                         published_id=published.id if published else None,
                         visibility=(published or rows[0]).visibility, previous_status=rows[0].status)
        # Disable the active row, even when a newer draft exists, so old citations
        # remain readable but cannot be attached to new messages.
        if published:
            published.status = "disabled"
    elif op == "restore":
        for version in rows:
            if version.id == doc.trash["published_id"]:
                version.status = "published"
        doc.trash = None
    else:
        if db.scalar(cited_documents(doc.batch_id).where(Version.document_id == doc.id)):
            fail("CITATION_EXISTS", f"《{doc.title}》有历史引用，无法永久删除")
        db.delete(doc)


@router.post("/bulk", summary="批量设置知识文档")
def bulk_settings(batch_id: UUID, body: KnowledgeBulkAction, actor: Manager, db: Database, key: Key = None):
    op = body.operation
    tags = list(dict.fromkeys(t.strip() for t in body.tags if t.strip()))
    if len({d.document_id for d in body.documents}) != len(body.documents):
        fail("DUPLICATE_DOCUMENT", "文档不能重复选择", 422)
    if op in ("add_tags", "remove_tags") and (not tags or any(len(t) > 200 for t in tags)):
        fail("INVALID_TAGS", "请填写标签，每个标签最多 200 字", 422)
    if op == "delete" and not body.reason.strip():
        fail("REASON_REQUIRED", "请填写删除原因", 422)
    if op == "purge" and body.confirmation != "永久删除":
        fail("CONFIRM_REQUIRED", "请输入永久删除以确认", 422)
    if op == "disable" and not body.reason.strip():
        fail("REASON_REQUIRED", "请填写停用原因", 422)
    rec, prior = begin(db, actor, "knowledge_bulk", body, key)
    if prior:
        return prior

    jobs = []
    changed = []
    now = actor.batch.clock_now
    profile = "hybrid" if resolve_models(db, batch_id, get_settings()).embedding_mode == "local" else "keyword"
    # Consistent lock order for overlapping selections. Commit after all checks pass.
    for target in sorted(body.documents, key=lambda d: d.document_id):
        doc, rows = lock(db, batch_id, target.document_id, target, target.version,
                         trashed=op in ("restore", "purge"))
        row = rows[0]
        if op in ("delete", "restore", "purge"):
            change_trash(db, actor, doc, rows, op, body.reason.strip())
        elif op in ("add_tags", "remove_tags"):
            old = doc.tags or []
            new = list(dict.fromkeys(old + tags)) if op == "add_tags" else [t for t in old if t not in tags]
            if old == new:
                continue
            if len(new) > 20:
                fail("TAG_LIMIT", f"《{doc.title}》设置后超过 20 个标签")
            doc.tags = new
        elif op == "disable":
            if row.status != "published":
                fail("INVALID_STATUS", f"《{doc.title}》未启用，请重新选择")
            row.status = "disabled"
        elif op == "enable":
            if row.status != "disabled" or any(r.status == "published" for r in rows):
                fail("INVALID_STATUS", f"《{doc.title}》仅可恢复已停用的文档")
            if row.valid_from > now or (row.valid_to and row.valid_to < now):
                fail("INVALID_RANGE", f"《{doc.title}》不在有效期内")
            if row.index_state != "ready":
                fail("INDEX_NOT_READY", f"《{doc.title}》请先重建索引")
            scope(row, row.visibility)
            row.status, row.published_by, row.published_at = "published", actor.user.id, now
        else:
            if row.status not in ("published", "disabled") or row.index_state in ("queued", "running"):
                fail("INDEX_BUSY", f"《{doc.title}》请先完成审核或等待索引完成")
            _, job_id = index(db, doc, row, profile, actor.user.id)
            if job_id:
                jobs.append(job_id)
        if op in ("enable", "restore") and profile == "hybrid":
            active = next((v for v in rows if v.status == "published"), None)
            if active:
                current = resolve_models(db, batch_id, get_settings()).embedding_model
                models = list(db.scalars(select(KnowledgeChunk.embedding_model).where(
                    KnowledgeChunk.batch_id == batch_id, KnowledgeChunk.version_id == active.id)))
                if any(name != current for name in (models or [active.embedding_model])):
                    try:
                        index_inline(db, doc, active, profile)
                    except RuntimeError:
                        fail("INDEX_FAILED", "恢复前重建索引失败，请检查向量模型")
        doc.row_version += 1
        changed.append(doc.id)

    result = dict(changed=len(changed), job_ids=jobs, duplicate=False)
    audit = AuditLog(id=uuid4(), batch_id=batch_id, actor_id=actor.user.id, actor_role=actor.user.role,
                     action_id=key, action_type="knowledge_bulk_" + op, resource_type="knowledge",
                     resource_id=key, result="succeeded", details={"documents": changed, "tags": tags,
                     "reason": body.reason.strip(), "result_snapshot": result})
    db.add(audit)
    rec.resource_id = str(audit.id)
    db.commit()
    failed = sum(enqueue_job(batch_id, job)["status"] == "failed" for job in jobs)
    return {**result, "queue_failed": failed}


def job_view(db, job):
    items = db.scalars(select(KnowledgeJobItem).where(
        KnowledgeJobItem.batch_id == job.batch_id, KnowledgeJobItem.job_id == job.id,
    ).order_by(KnowledgeJobItem.id)).all()
    return {
        "id": job.id,
        "document_id": job.document_id,
        "version_id": job.version_id,
        "job_type": job.job_type,
        "status": job.status,
        "total_items": job.total_items,
        "completed_items": job.completed_items,
        "failed_items": job.failed_items,
        "attempt": job.attempt,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "items": [{
            "id": item.id,
            "chunk_id": item.chunk_id,
            "status": item.status,
            "attempt": item.attempt,
            "error_code": item.error_code,
            "error_message": item.error_message,
        } for item in items],
    }


@jobs_router.get("", summary="查询知识索引任务")
def list_jobs(batch_id: UUID, actor: Manager, db: Database,
              limit: Annotated[int, Query(ge=1, le=100)] = 30):
    jobs = db.scalars(select(KnowledgeJob).where(
        KnowledgeJob.batch_id == batch_id,
        ~KnowledgeJob.document_id.in_(select(Document.id).where(
            Document.batch_id == batch_id, Document.trash.is_not(None))),
    ).order_by(desc(KnowledgeJob.created_at)).limit(limit)).all()
    return {"items": [job_view(db, job) for job in jobs]}


@jobs_router.get("/{job_id}", summary="查看知识索引任务详情")
def get_job(batch_id: UUID, job_id: str, actor: Manager, db: Database):
    job = db.get(KnowledgeJob, (batch_id, job_id))
    if not job:
        fail("KNOWLEDGE_JOB_NOT_FOUND", "找不到索引任务", 404)
    return job_view(db, job)


@jobs_router.post("/{job_id}:retry", summary="重试失败的知识索引片段")
def retry_job(batch_id: UUID, job_id: str, actor: Manager, db: Database):
    from app.db.models import DemoBatch
    db.execute(select(DemoBatch.id).where(DemoBatch.id == batch_id).with_for_update(read=True))
    job = db.get(KnowledgeJob, (batch_id, job_id), with_for_update=True)
    if not job:
        fail("KNOWLEDGE_JOB_NOT_FOUND", "找不到索引任务", 404)
    doc = db.get(Document, (batch_id, job.document_id), with_for_update=True)
    if not doc or doc.trash:
        fail("TRASH_CONFLICT", "请先从回收站恢复文档")
    if job.status not in {"partial", "failed"} or not job.failed_items:
        fail("JOB_NOT_RETRYABLE", "只有已结束且存在失败片段的任务可以重试")
    failed = db.scalars(select(KnowledgeJobItem).where(
        KnowledgeJobItem.batch_id == batch_id,
        KnowledgeJobItem.job_id == job_id,
        KnowledgeJobItem.status == "failed",
    ).with_for_update()).all()
    if not failed:
        fail("JOB_NOT_RETRYABLE", "任务中没有可重试的片段")
    for item in failed:
        item.status = "queued"
        item.error_code = item.error_message = None
        item.started_at = item.finished_at = None
    job.status = "queued"
    job.failed_items = 0
    job.error_code = job.error_message = None
    job.finished_at = None
    version = db.get(Version, (batch_id, job.version_id), with_for_update=True)
    if version:
        version.index_state = "queued"
    db.commit()
    dispatch = enqueue_job(batch_id, job_id)
    db.refresh(job)
    result = job_view(db, job)
    result["dispatch_status"] = dispatch["status"]
    return result
