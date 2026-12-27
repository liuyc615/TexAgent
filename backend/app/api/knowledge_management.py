"""Manager review operations. A document lock serializes changes to all its versions."""
import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import (
    AuditLog, IdempotencyRecord, KnowledgeChunk, KnowledgeDocument as Document,
    KnowledgeVersion as Version, Product, User,
)
from app.db.session import get_db
from app.dependencies.auth import Actor, require
from app.schemas import (
    DisableAction, KnowledgeDocumentCreate, KnowledgeVersionChange, KnowledgeVersionCreate,
    PrepareAction, PublishAction,
)
from app.services.knowledge_index import prepare_chunks
from app.services.specifications import extract

router = APIRouter(prefix="/batches/{batch_id}/knowledge/documents", tags=["Knowledge review"])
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


def lock(db, batch_id, document_id, body, version=None):
    doc = db.get(Document, (batch_id, document_id), with_for_update=True, populate_existing=True)
    if not doc:
        fail("NOT_FOUND", "未找到文档", 404)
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


@router.post("", status_code=201, summary="创建人工知识草稿")
def create(batch_id: UUID, body: KnowledgeDocumentCreate, actor: Manager, db: Database, key: Key = None):
    rec, prior = begin(db, actor, "knowledge_create", body, key)
    if prior:
        return prior
    doc = Document(batch_id=batch_id, id="KM-" + uuid4().hex[:12], title=body.title.strip(), row_version=1)
    row = Version(batch_id=batch_id, document_id=doc.id, version=1, id=doc.id+"@1",
                  status="draft", source_type="manual")
    fill(db, actor, row, body)
    db.add(doc)
    db.flush()
    db.add(row)
    return finish(db, actor, doc, row, "knowledge_draft_created", rec)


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
    db.add(row)
    doc.row_version += 1
    return finish(db, actor, doc, row, "knowledge_version_created", rec)


@router.patch("/{document_id}/versions/{version}", summary="修改人工草稿并清除旧索引")
def edit(batch_id: UUID, document_id: str, version: int, body: KnowledgeVersionChange,
         actor: Manager, db: Database, key: Key = None):
    rec, prior = begin(db, actor, "knowledge_edit", body, key, document_id, version)
    if prior:
        return prior
    doc, rows = lock(db, batch_id, document_id, body, version)
    row = rows[0]
    if row.status != "draft" or row.source_type != "manual":
        fail("INVALID_DRAFT", "仅可编辑人工草稿，原件片段和工单经验需保留来源")
    fill(db, actor, row, body)
    doc.row_version += 1
    return finish(db, actor, doc, row, "knowledge_draft_updated", rec)


def index(db, doc, row, profile):
    chunks = list(db.scalars(select(KnowledgeChunk).where(
        KnowledgeChunk.batch_id == doc.batch_id, KnowledgeChunk.version_id == row.id,
    ).order_by(KnowledgeChunk.ordinal)))
    if profile == "hybrid":
        prepare_chunks(chunks or [row], row.title_snapshot or doc.title)
    row.index_state, row.index_profile = "ready", profile
    row.prepared_hash = fingerprint(row)
    return len(chunks) or 1


def fingerprint(row):
    return digest({k: getattr(row, k) for k in (
        "title_snapshot", "category", "owner_id", "trust_level", "visibility", "allowed_roles",
        "product_id", "color_code", "valid_from", "valid_to", "body", "facts", "index_profile",
        "source_type", "source_import_id", "source_group", "source_ticket_id",
    )})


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
    profile = body.profile or ("hybrid" if get_settings().embedding_mode == "local" else "keyword")
    if profile == "hybrid" and get_settings().embedding_mode != "local":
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
        count = index(db, doc, row, profile)
    except RuntimeError as exc:
        fail("INDEX_NOT_READY", str(exc))
    doc.row_version += 1
    published = next((v.version for v in rows if v.status == "published"), None)
    return finish(db, actor, doc, row, "knowledge_index_prepared", rec, index_profile=profile,
                  chunk_count=count, expected_published_version=published)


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
    hybrid = get_settings().embedding_mode == "local"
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
            index(db, doc, row, "hybrid" if hybrid else "keyword")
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
