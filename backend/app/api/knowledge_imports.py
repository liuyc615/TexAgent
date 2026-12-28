"""Manager-only import, review and confirmation. Previewing never publishes content."""
import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    KnowledgeChunk, KnowledgeDocument, KnowledgeImport, KnowledgeVersion, Product,
)
from app.db.session import get_db
from app.dependencies.auth import Actor, require
from app.services.authorization import record
from app.services.knowledge_jobs import create_index_job, enqueue_job
from app.core.config import get_settings
from app.services.model_library import resolve_models
from app.services.knowledge_files import (
    FORMATS, MAX_FILE, InvalidFile, Options, TooLarge, parse_file,
)

router = APIRouter(prefix="/batches/{batch_id}/knowledge/imports", tags=["Knowledge imports"])
Manager = Annotated[Actor, Depends(require("knowledge:publish"))]
Database = Annotated[Session, Depends(get_db)]


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_hash: str
    options: Options


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_id: str


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_hash: str
    visibility: Literal["public", "internal"] | None = None
    tags: list[str] | None = Field(default=None, max_length=20)
    groups: list[Target] = Field(min_length=1, max_length=100)
    acknowledge_warnings: bool = Field(default=False, strict=True)


class PreviewChunk(BaseModel):
    section_path: str
    start_char: int
    end_char: int
    text: str
    source_spans: list[dict]


class PreviewGroup(BaseModel):
    group_id: str
    title: str
    product_id: str | None
    color_code: str | None
    body: str
    chunks: list[PreviewChunk]


class SavedDraft(BaseModel):
    id: str
    version: int
    title: str
    group_id: str
    chunk_count: int
    visibility: Literal["internal", "public"]


class ImportPreview(BaseModel):
    import_id: str
    filename: str
    preview_hash: str
    status: Literal["ready", "confirmed"]
    groups: list[PreviewGroup]
    warnings: list[str]
    options: Options
    length_unit: Literal["tokens", "characters"]
    chunk_count: int
    drafts: list[SavedDraft]


class ImportConfirmation(BaseModel):
    drafts: list[SavedDraft]
    duplicate: bool
    jobs: list[dict] = Field(default_factory=list)


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _error(status, code, message):
    return HTTPException(status, {"code": code, "message": message})


def _parse(db, item, data, options):
    try:
        manifest = parse_file(item.original_name, data, options)
    except TooLarge as exc:
        raise _error(413, "IMPORT_LIMIT", str(exc)) from exc
    except InvalidFile as exc:
        raise _error(422, "IMPORT_INVALID", str(exc)) from exc
    known = set(db.scalars(select(Product.id).where(Product.batch_id == item.batch_id)))
    invalid = sorted({group["product_id"] for group in manifest["groups"]
                      if group["product_id"] and group["product_id"] not in known})
    if invalid:
        raise _error(422, "PRODUCT_NOT_FOUND", "批次中没有以下型号，请核对后再导入：" + "、".join(invalid[:5]))
    item.manifest = manifest
    item.preview_hash = _hash([item.file_sha256, manifest])
    item.status = "ready"


def _response(item):
    return {"import_id": item.id, "filename": item.original_name,
            "preview_hash": item.preview_hash, "status": item.status,
            **item.manifest, "drafts": (item.confirmation or {}).get("drafts", [])}


def _get(db, batch_id, import_id, *, lock=False):
    stmt = select(KnowledgeImport).where(
        KnowledgeImport.batch_id == batch_id, KnowledgeImport.id == import_id,
    )
    item = db.scalar(stmt.with_for_update() if lock else stmt)
    if item is None:
        raise _error(404, "IMPORT_NOT_FOUND", "找不到这次导入。")
    return item


def _check_preview(item, expected):
    if expected != item.preview_hash:
        raise _error(409, "PREVIEW_STALE", "预览已更新，请重新核对。")


@router.post("", status_code=201, summary="上传知识文件并预览分组、原文位置和切片",
             response_model=ImportPreview)
def upload(
    batch_id: UUID, actor: Manager, db: Database, file: Annotated[UploadFile, File()],
    action_id: Annotated[str, Form(min_length=1, max_length=100)],
    options: Annotated[str, Form(max_length=4096)] = "{}",
):
    filename = Path((file.filename or "").replace("\\", "/")).name
    if len(filename) > 255 or "\x00" in filename or Path(filename).suffix.lower() not in FORMATS:
        raise _error(415, "UNSUPPORTED_FORMAT", "仅支持 PDF、DOCX、XLSX、CSV、Markdown 和 TXT。")
    try:
        parsed = Options.model_validate_json(options)
    except ValidationError as exc:
        raise _error(422, "INVALID_OPTIONS", "请检查解析选项。") from exc
    data = file.file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise _error(413, "IMPORT_LIMIT", "文件不能超过 10 MB。")
    digest = hashlib.sha256(data).hexdigest()
    request_hash = _hash([filename, digest, parsed.model_dump()])
    prior = select(KnowledgeImport).where(
        KnowledgeImport.batch_id == batch_id, KnowledgeImport.created_by == actor.user.id,
        KnowledgeImport.action_id == action_id,
    )
    item = db.scalar(prior)
    if not item:
        item = KnowledgeImport(
            batch_id=batch_id, id="IMP-" + uuid4().hex, created_by=actor.user.id,
            original_name=filename, original=data, file_sha256=digest,
            request_hash=request_hash, action_id=action_id,
        )
        _parse(db, item, data, parsed)
        db.add(item)
        record(db, actor, "knowledge_previewed", "knowledge_import", item.id)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            item = db.scalar(prior)
            if item is None:
                raise
    if item.request_hash != request_hash:
        raise _error(409, "ACTION_ID_REUSED", "同一个上传操作不能用于不同的文件或选项。")
    return _response(item)


@router.get("/{import_id}", summary="读取本批次的文件预览", response_model=ImportPreview)
def details(batch_id: UUID, import_id: str, actor: Manager, db: Database):
    return _response(_get(db, batch_id, import_id))


@router.post("/{import_id}:preview", summary="调整解析选项并重新预览", response_model=ImportPreview)
def preview(batch_id: UUID, import_id: str, body: PreviewRequest, actor: Manager, db: Database):
    item = _get(db, batch_id, import_id, lock=True)
    if item.confirmation:
        raise _error(409, "ALREADY_CONFIRMED", "该次导入已经确认。")
    if item.manifest["options"] != body.options.model_dump():
        _check_preview(item, body.preview_hash)
        _parse(db, item, item.original, body.options)
        db.commit()
    return _response(item)


@router.post("/{import_id}:confirm", status_code=201, summary="导入所选分组并自动建立索引",
             response_model=ImportConfirmation)
def confirm(batch_id: UUID, import_id: str, body: ConfirmRequest, actor: Manager, db: Database):
    from app.db.models import DemoBatch
    db.execute(select(DemoBatch.id).where(DemoBatch.id == batch_id).with_for_update(read=True))
    item = _get(db, batch_id, import_id, lock=True)
    _check_preview(item, body.preview_hash)
    request_hash = _hash(body.model_dump())
    if item.confirmation:
        if item.confirmation["hash"] != request_hash:
            raise _error(409, "ALREADY_CONFIRMED", "该次导入已按其他选项确认。")
        return {"drafts": item.confirmation["drafts"], "jobs": item.confirmation.get("jobs", []), "duplicate": True}
    if item.manifest["warnings"] and not body.acknowledge_warnings:
        raise _error(409, "REVIEW_REQUIRED", "请先核对并确认解析提示。")
    groups = {g["group_id"]: g for g in item.manifest["groups"]}
    selected = {t.group_id for t in body.groups}
    if not selected <= groups.keys() or len(selected) != len(body.groups):
        raise _error(422, "INVALID_GROUP", "分组重复或不存在。")
    # Serialize same-name confirmations, including concurrent first uploads.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"{batch_id}:{item.original_name}", 0))))
    drafts, jobs = [], []
    for target in sorted(body.groups, key=lambda t: t.group_id):
        group = groups[target.group_id]
        doc_id = db.scalar(select(KnowledgeVersion.document_id).join(KnowledgeImport,
            (KnowledgeImport.batch_id == KnowledgeVersion.batch_id) &
            (KnowledgeImport.id == KnowledgeVersion.source_import_id)
        ).where(KnowledgeImport.batch_id == batch_id, KnowledgeImport.original_name == item.original_name,
                KnowledgeVersion.source_group == target.group_id
        ).order_by(KnowledgeImport.created_at.desc(), KnowledgeVersion.version.desc(), KnowledgeVersion.id).limit(1))
        previous = None
        title = group["title"]
        if doc_id:
            doc = db.scalar(select(KnowledgeDocument).where(
                KnowledgeDocument.batch_id == batch_id, KnowledgeDocument.id == doc_id,
            ).with_for_update())
            if not doc:
                raise _error(404, "NOT_FOUND", "目标文档不存在。")
            if doc.trash:
                raise _error(409, "DOCUMENT_TRASHED", "同名文档在回收站中，请先恢复或更改文件名。")
            latest = db.scalar(select(KnowledgeVersion).where(
                KnowledgeVersion.batch_id == batch_id, KnowledgeVersion.document_id == doc_id,
            ).order_by(KnowledgeVersion.version.desc()).limit(1))
            if not latest:
                raise _error(409, "KNOWLEDGE_VERSION_CONFLICT", "找不到可替换的文档内容。")
            previous = db.scalar(select(KnowledgeVersion).where(
                KnowledgeVersion.batch_id == batch_id, KnowledgeVersion.document_id == doc_id,
                KnowledgeVersion.status == "published"))
            if latest.status == "draft":
                latest.status = "disabled"
            number = latest.version + 1
            doc.row_version += 1
        else:
            doc_id, number, title = "KF-" + uuid4().hex[:12], 1, group["title"]
            doc = KnowledgeDocument(batch_id=batch_id, id=doc_id, title=title, created_by=actor.user.id,
                                    tags=["文件导入"])
            db.add(doc)
            db.flush()
        if body.tags is not None:
            doc.tags = list(dict.fromkeys(t.strip() for t in body.tags if t.strip()))
        visibility = body.visibility or (previous.visibility if previous else "internal")
        version_id = f"{doc_id}@{number}"
        version = KnowledgeVersion(
            batch_id=batch_id, id=version_id, document_id=doc_id, version=number,
            product_id=group["product_id"], body=group["body"], status="draft",
            title_snapshot=title, source_type="file", source_import_id=import_id,
            source_group=target.group_id, color_code=group["color_code"], owner_id=actor.user.id,
            visibility=visibility, allowed_roles=previous.allowed_roles if previous else ["agent", "manager"], valid_from=actor.batch.initial_time,
        )
        db.add(version)
        db.flush()
        for ordinal, chunk in enumerate(group["chunks"]):
            db.add(KnowledgeChunk(
                batch_id=batch_id, version_id=version_id, id=f"{version_id}#{ordinal}",
                import_id=import_id, ordinal=ordinal, color_code=group["color_code"], **chunk,
            ))
        db.flush()
        drafts.append({"id": doc_id, "version": number, "title": title, "group_id": target.group_id,
                       "chunk_count": len(group["chunks"]), "visibility": visibility})
        profile = "hybrid" if resolve_models(db, batch_id, get_settings()).embedding_mode == "local" else "keyword"
        if profile == "keyword":
            if previous:
                previous.status = "disabled"
                db.flush()
            version.index_state, version.status = "ready", "published"
            version.index_profile = profile
            version.published_by, version.published_at = actor.user.id, actor.batch.clock_now
            doc.title = title
            jobs.append({"document_id": doc_id, "version_id": version_id,
                         "status": "ready", "total_items": len(group["chunks"]) or 1})
        else:
            job = create_index_job(db, doc, version, profile, actor.user.id)
            jobs.append({"id": job.id, "document_id": doc_id, "version_id": version_id,
                         "status": job.status, "total_items": job.total_items})
    item.confirmation = {"hash": request_hash, "drafts": drafts, "jobs": jobs}
    item.status = "confirmed"
    record(db, actor, "knowledge_imported", "knowledge_import", item.id,
           {"versions": [f"{d['id']}@{d['version']}" for d in drafts]})
    db.commit()
    dispatched = []
    for job in jobs:
        result = enqueue_job(batch_id, job["id"]) if job.get("id") else {"status": "ready"}
        dispatched.append({**job, "status": result["status"], "error_message": result.get("error_message")})
    return {"drafts": drafts, "jobs": dispatched, "duplicate": False}
