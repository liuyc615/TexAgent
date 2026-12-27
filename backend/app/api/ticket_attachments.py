"""Batch-scoped internal ticket attachment upload and download."""
import hashlib
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Ticket, TicketAttachment
from app.db.session import get_db
from app.dependencies.auth import Actor, current_actor, require
from app.services.authorization import record, ticket_for_update, ticket_filter

router = APIRouter(tags=["Ticket attachments"])
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENTS_PER_TICKET = 20
MIME_TYPES = {
    ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".webp": "image/webp", ".txt": "text/plain",
    ".csv": "text/csv", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def _attachment(item: TicketAttachment) -> dict:
    return {
        "attachment_id": item.id, "ticket_id": item.ticket_id,
        "filename": item.filename, "content_type": item.content_type,
        "size_bytes": item.size_bytes, "uploaded_by": item.uploaded_by,
        "created_at": item.created_at,
        "download_url": f"/api/v1/batches/{item.batch_id}/tickets/{item.ticket_id}/attachments/{item.id}",
    }


def _visible_attachment(db: Session, actor: Actor, batch_id: UUID, ticket_id: str, attachment_id: str):
    ticket = db.scalar(select(Ticket).where(
        Ticket.batch_id == batch_id, Ticket.id == ticket_id, ticket_filter(actor),
    ))
    if ticket is None:
        raise HTTPException(404, {"code": "TICKET_NOT_FOUND", "message": "工单不可用"})
    item = db.scalar(select(TicketAttachment).join(
        Ticket,
        (TicketAttachment.batch_id == Ticket.batch_id)
        & (TicketAttachment.ticket_id == Ticket.id),
    ).where(
        TicketAttachment.batch_id == batch_id, TicketAttachment.ticket_id == ticket_id,
        TicketAttachment.id == attachment_id,
        ticket_filter(actor),
    ))
    if item is None:
        raise HTTPException(404, {"code": "ATTACHMENT_NOT_FOUND", "message": "附件不可用"})
    return item


@router.get("/batches/{batch_id}/tickets/{ticket_id}/attachments", summary="查询工单内部附件")
def list_attachments(batch_id: UUID, ticket_id: str,
                     actor: Actor = Depends(require("ticket:read")), db: Session = Depends(get_db)) -> dict:
    ticket = db.scalar(select(Ticket).where(
        Ticket.batch_id == batch_id, Ticket.id == ticket_id, ticket_filter(actor),
    ))
    if ticket is None:
        raise HTTPException(404, {"code": "TICKET_NOT_FOUND", "message": "工单不可用"})
    rows = db.scalars(select(TicketAttachment).where(
        TicketAttachment.batch_id == batch_id, TicketAttachment.ticket_id == ticket_id,
    ).order_by(TicketAttachment.created_at, TicketAttachment.id)).all()
    return {"items": [_attachment(item) for item in rows]}


@router.post("/batches/{batch_id}/tickets/{ticket_id}/attachments", status_code=201,
             summary="上传工单内部附件")
def upload_attachment(batch_id: UUID, ticket_id: str,
                      file: UploadFile = File(...), action_id: str = Form(..., min_length=1, max_length=100),
                      actor: Actor = Depends(require("ticket:process")), db: Session = Depends(get_db)) -> dict:
    ticket_for_update(db, actor, ticket_id)
    filename = Path((file.filename or "").replace("\\", "/")).name.strip()
    extension = Path(filename).suffix.lower()
    if not filename or len(filename) > 255 or "\x00" in filename or extension not in MIME_TYPES:
        raise HTTPException(415, {"code": "UNSUPPORTED_ATTACHMENT", "message": "仅支持 PDF、图片、DOCX、XLSX、CSV 和 TXT 文件"})
    data = file.file.read(MAX_ATTACHMENT_BYTES + 1)
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(413, {"code": "ATTACHMENT_LIMIT", "message": "单个附件不能超过 10 MB"})
    if not data:
        raise HTTPException(422, {"code": "EMPTY_ATTACHMENT", "message": "不能上传空文件"})
    digest = hashlib.sha256(data).hexdigest()
    request_hash = hashlib.sha256(f"{ticket_id}\0{filename}\0{digest}".encode()).hexdigest()
    prior = db.scalar(select(TicketAttachment).where(
        TicketAttachment.batch_id == batch_id, TicketAttachment.uploaded_by == actor.user.id,
        TicketAttachment.action_id == action_id,
    ))
    if prior:
        if prior.request_hash != request_hash:
            raise HTTPException(409, {"code": "ACTION_ID_REUSED", "message": "上传操作编号已用于其他文件"})
        return {**_attachment(prior), "duplicate": True}
    count = db.scalar(select(func.count()).select_from(TicketAttachment).where(
        TicketAttachment.batch_id == batch_id, TicketAttachment.ticket_id == ticket_id,
    )) or 0
    if count >= MAX_ATTACHMENTS_PER_TICKET:
        raise HTTPException(413, {"code": "ATTACHMENT_COUNT_LIMIT", "message": "每张工单最多保存 20 个附件"})
    item = TicketAttachment(
        batch_id=batch_id, id="ATT-" + uuid4().hex, ticket_id=ticket_id,
        filename=filename, content_type=MIME_TYPES[extension], sha256=digest,
        size_bytes=len(data), data=data, uploaded_by=actor.user.id,
        action_id=action_id, request_hash=request_hash, created_at=actor.batch.clock_now,
    )
    db.add(item)
    record(db, actor, "ticket_attachment_uploaded", "ticket_attachment", item.id,
           {"ticket_id": ticket_id, "size_bytes": len(data), "sha256": digest})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        prior = db.scalar(select(TicketAttachment).where(
            TicketAttachment.batch_id == batch_id, TicketAttachment.uploaded_by == actor.user.id,
            TicketAttachment.action_id == action_id,
        ))
        if prior and prior.request_hash == request_hash:
            return {**_attachment(prior), "duplicate": True}
        raise
    db.refresh(item)
    return {**_attachment(item), "duplicate": False}


@router.get("/batches/{batch_id}/tickets/{ticket_id}/attachments/{attachment_id}",
            summary="下载授权范围内的工单附件")
def download_attachment(batch_id: UUID, ticket_id: str, attachment_id: str,
                        actor: Actor = Depends(require("ticket:read")), db: Session = Depends(get_db)) -> Response:
    item = _visible_attachment(db, actor, batch_id, ticket_id, attachment_id)
    disposition = "attachment; filename*=UTF-8''" + quote(item.filename, safe="")
    return Response(item.data, media_type=item.content_type, headers={
        "Content-Disposition": disposition, "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })
