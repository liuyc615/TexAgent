"""Evidence selected by a run, and the separate, immutable use on outbound messages."""
from collections import defaultdict
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from app.agent.entities import extract_entities
from app.services.specifications import supported_claims
from app.db.models import (
    AiRun, KnowledgeChunk, KnowledgeCitation as Citation, KnowledgeVersion as Version,
    Message, MessageKnowledgeRef as Link,
)


def capture(run, result):
    summary = next((e["output_summary"] for e in reversed(result["trace_events"])
                    if e["node"] == "compose"), {})
    used = set(summary.get("draft_evidence_refs", []))
    attempted = (summary.get("model_call") or {}).get("attempted", False)
    citations = []
    seen = set()
    for hit in result["evidence"]:
        if hit["kind"] != "knowledge" or hit["status"] != "ok":
            continue
        ref = hit["reference"]
        staff = hit.get("visibility") == "internal"
        if ref not in (run.staff_evidence_refs if staff else run.evidence_refs) or (staff, ref) in seen:
            continue
        seen.add((staff, ref))
        citations.append(Citation(
            batch_id=run.batch_id, id=str(uuid4()), run_id=run.id,
            source_message_id=run.message_id, version_id=ref.split("#")[0],
            chunk_id=ref if hit["imported"] else None, reference=ref,
            purpose="staff" if staff else "customer", rank=hit["rank"],
            lexical_score=hit.get("lexical_score"), cosine_score=hit.get("cosine_score"),
            rrf_rank=hit["rrf_rank"], rrf_score=hit["score"] if hit["rrf_rank"] else None,
            rerank_score=hit["rerank_score"], prompt_included=not staff and attempted,
            draft_used=not staff and ref in used, field_names=hit.get("field_names", []),
            quote_snapshot={k: hit[k] for k in (
                "title", "document_id", "version", "chunk_id", "section_path", "product_id",
                "start_char", "end_char", "body", "source_spans",
            )},
        ))
    return citations


def active(version, clock):
    return (version.status == "published" and version.visibility == "public"
            and version.valid_from <= clock and (not version.valid_to or version.valid_to >= clock))


def eligible(db, batch, citations, entities, subjects=None):
    if not citations:
        return True
    versions = {v.id: v for v in db.scalars(select(Version).where(
        Version.batch_id == batch.id, Version.id.in_({c.version_id for c in citations}),
    ).order_by(Version.document_id, Version.id).with_for_update(read=True)
        .execution_options(populate_existing=True))}
    for c in citations:
        v = versions.get(c.version_id)
        if c.purpose != "customer" or not v or not active(v, batch.clock_now):
            return False
        scope=(subjects or {}).get(c.reference,entities)
        if v.product_id and v.product_id != scope.get("product_id"):
            return False
        if v.color_code and v.color_code != scope.get("color_code"):
            return False
        body = v.body
        if c.chunk_id:
            chunk = db.get(KnowledgeChunk, (batch.id, c.chunk_id))
            if not chunk or chunk.version_id != v.id or (
                chunk.color_code and chunk.color_code != scope.get("color_code")
            ):
                return False
            body = chunk.text
        if c.quote_snapshot["body"] != body:
            return False
    return True


def for_send(db, batch, conversation, body, run=None):
    source = db.scalar(select(Message).where(
        Message.batch_id == batch.id, Message.conversation_id == conversation.id,
        Message.direction == "inbound", (Message.ingested_at.is_(None) | Message.inbound_seq.is_not(None)),
    ).order_by(Message.inbound_seq.desc().nullslast(), Message.created_at.desc(), Message.id.desc()).limit(1))
    if conversation.status == "closed" or (run and (not source or source.id != run.message_id)):
        raise HTTPException(409, {"code": "STALE_CONVERSATION", "message": "请核对最新客户消息"})
    if not source:
        if body.citation_ids:
            raise HTTPException(409, {"code": "SOURCE_REQUIRED", "message": "引用需要关联客户消息"})
        return []
    rows = list(db.scalars(select(Citation).where(
        Citation.batch_id == batch.id, Citation.source_message_id == source.id,
        Citation.purpose == "customer",
        (Citation.run_id == run.id) | Citation.run_id.is_(None) if run else Citation.run_id.is_(None),
    ).order_by(Citation.rank, Citation.id)))
    if body.citation_ids is None:
        rows = [c for c in rows if c.draft_used]
        if rows and (body.body or run.reply_draft) != run.original_reply_draft:
            raise HTTPException(409, {"code": "CITATIONS_REQUIRED", "message": "修改正文后请重新确认引用"})
    else:
        selected = set(body.citation_ids)
        rows = [c for c in rows if c.id in selected]
        if len(rows) != len(selected) or len({c.reference for c in rows}) != len(body.citation_ids):
            raise HTTPException(409, {"code": "INVALID_CITATION", "message": "请仅选择本轮公开引用，每段限选一次"})
    if run and (body.body or run.reply_draft) == run.original_reply_draft:
        required = set(db.scalars(select(Citation.id).where(
            Citation.batch_id == batch.id, Citation.run_id == run.id, Citation.draft_used,
        )))
        if not required.issubset({c.id for c in rows}):
            raise HTTPException(409, {"code": "CITATIONS_REQUIRED", "message": "原稿所用依据未确认，请核对内容"})
    metadata = run.model_metadata or {} if run else {}
    execution = metadata.get("execution") or metadata.get("v2") or {}
    subjects=execution.get("subjects")
    if rows and not eligible(db, batch, rows, source_entities(db, source),subjects):
        raise HTTPException(409, {"code": "EVIDENCE_STALE", "message": "引用已失效或不适用，请重新核对"})
    facts = []
    for citation in rows:
        version = db.get(Version, (batch.id, citation.version_id))
        if version.trust_level != "authoritative":
            continue
        quote = citation.quote_snapshot
        approved = set(citation.field_names) if subjects and citation.reference in subjects else None
        facts.append({key: value for key, value in version.facts.items()
                      if approved is None or key in approved
                      if quote["start_char"] <= value["span"][0] < value["span"][1] <= quote["end_char"]})
    if not supported_claims(body.body or run.reply_draft, facts):
        raise HTTPException(409, {"code": "UNSUPPORTED_SPEC_CLAIM", "message": "规格结论与所选核准依据不一致，请复核"})
    return rows


def source_entities(db, source):
    entities = db.scalar(select(AiRun.entities).where(
        AiRun.batch_id == source.batch_id, AiRun.message_id == source.id,
    )) or {}
    return {**extract_entities(source.content), **entities}


def link(db, message, citations, actor):
    if not citations:
        return
    db.flush()
    db.add_all([Link(batch_id=message.batch_id, outbound_message_id=message.id,
                     citation_id=c.id, confirmed_by=actor) for c in citations])


def describe(c, v, clock):
    return {"citation_id": c.id, "reference": c.reference, "purpose": c.purpose,
            "rank": c.rank, "prompt_included": c.prompt_included, "draft_used": c.draft_used,
            "field_names": c.field_names, "reusable": c.purpose == "customer" and active(v, clock),
            "quote": c.quote_snapshot}


def timeline_refs(db, batch, ids):
    items = defaultdict(list)
    if ids:
        for link_row, c, v in db.execute(select(Link, Citation, Version).join_from(Link, Citation)
                                       .join_from(Citation, Version).where(
            Link.batch_id == batch.id, Link.outbound_message_id.in_(ids), Citation.purpose == "customer",
        ).order_by(Citation.rank, Citation.id)):
            items[link_row.outbound_message_id].append({
                **describe(c, v, batch.clock_now), "confirmed_by": link_row.confirmed_by,
            })
    return items
