"""Synthetic service analysis, grouped by the time of the originating inbound message."""
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from app.core.timezone import SHANGHAI
from app.db.models import (
    AiRun, AuditLog, Conversation, Customer, KnowledgeCitation, Message, MessageKnowledgeRef, Ticket, TraceEvent,
)
from app.dependencies.auth import Actor
from app.services.authorization import conversation_filter, ticket_filter


def _cost(run: AiRun) -> dict:
    metadata = run.model_metadata or {}
    attempts = [call for call in metadata.get("calls", []) if call.get("attempted")]
    cny = metadata.get("currency") == "CNY"
    return {
        "calls": len(attempts),
        "estimated_cost_cny": (run.estimated_cost_cny or Decimal(0)) if cny else Decimal(0),
        "unpriced_call_count": max(int(metadata.get("unpriced_call_count", 0)),
                                   sum(c.get("estimated_cost_cny") is None for c in attempts)) if cny else 0,
        "legacy_usd_call_count": 0 if cny else max(len(attempts), int(bool(run.estimated_cost))),
    }


def issues(db: Session, actor: Actor) -> dict:
    bid = actor.batch.id
    allowed = select(Conversation.id).where(Conversation.batch_id == bid, conversation_filter(actor))
    query = select(AiRun.id).where(AiRun.batch_id == bid, AiRun.conversation_id.in_(allowed))
    stock = Counter()
    for summary in db.scalars(select(TraceEvent.output_summary).where(
            TraceEvent.batch_id == bid, TraceEvent.run_id.in_(query), TraceEvent.node == "query")):
        for result in summary.get("results", []):
            if result.get("kind") != "stock":
                continue
            status = result.get("status")
            amount = result.get("available_quantity")
            if status == "ok":
                status = "unknown" if amount is None else "zero" if Decimal(str(amount)) == 0 else "available"
            stock[status or "unknown"] += 1
    ticket_sources = set(db.scalars(select(Ticket.message_id).where(
        Ticket.batch_id == bid, Ticket.source_type == "created", ticket_filter(actor))))
    out = aliased(Message)
    rows = db.execute(select(AiRun, Message.created_at, out.status, Conversation.channel,
                             Conversation.customer_id, Customer.name).select_from(AiRun)
        .join(Conversation, (Conversation.batch_id == bid) & (Conversation.id == AiRun.conversation_id))
        .outerjoin(Customer, (Customer.batch_id == bid) & (Customer.id == Conversation.customer_id))
        .join(Message, (Message.batch_id == bid) & (Message.id == AiRun.message_id))
        .outerjoin(out, (out.batch_id == bid) & (out.conversation_id == AiRun.conversation_id)
                   & (out.id == AiRun.id + "-AI") & (out.direction == "outbound"))
        .where(AiRun.batch_id == bid, conversation_filter(actor)))
    counts, low, manual, converted = Counter(), Counter(), Counter(), Counter()
    sessions, sent, topics = defaultdict(set), defaultdict(set), defaultdict(Counter)
    costs = defaultdict(Counter)
    calls = 0
    labels = {}
    today = actor.batch.clock_now.astimezone(SHANGHAI).date()
    for run, at, status, channel, customer, name in rows:
        day, intent = at.astimezone(SHANGHAI).date(), run.intent
        counts[intent] += 1
        topics[day][intent] += 1
        converted[intent] += run.message_id in ticket_sources
        manual[intent] += run.route in {"review", "handoff", "human_only"}
        for key in (day, intent):
            sessions[key].add(run.conversation_id)
            if status == "sent":
                sent[key].add(run.conversation_id)
        metadata = run.model_metadata or {}
        low[intent] += any(c.get("error_code") == "LOW_CONFIDENCE" for c in metadata.get("calls", []))
        cost = _cost(run)
        calls += cost["calls"]
        if "cost:read" in actor.grants:
            labels["customer", customer or ""] = name or customer or "未绑定"
            for key in (("channel", channel), ("customer", customer or ""), ("day", day.isoformat())):
                costs[key].update(cost)

    def rates(key):
        n = len(sessions[key])
        return {"sessions": n, "auto": len(sent[key]), "rate": round(len(sent[key]) / n, 4) if n else None}

    return {
        "stock": stock, "calls": calls,
        "issues": [{"intent": key, "count": count, "low": low[key], "manual": manual[key],
                    "converted": converted[key], **rates(key)} for key, count in counts.most_common()],
        "daily": [{"date": day, "topics": topics[day], **rates(day)}
                  for day in (today - timedelta(days=i) for i in reversed(range(7)))],
        **({"costs": [{"group": group, "key": key, "label": labels.get((group, key), key),
                       "currency": "CNY", **bucket}
                      for (group, key), bucket in sorted(costs.items())]} if "cost:read" in actor.grants else {}),
    }


def examples(db: Session, actor: Actor, intent: str, page: int) -> dict:
    bid = actor.batch.id
    allowed = select(Conversation.id).where(Conversation.batch_id == bid, conversation_filter(actor))
    rows = db.execute(select(AiRun, Message.content).join_from(AiRun, Message,
        (Message.batch_id == bid) & (Message.id == AiRun.message_id)).where(
        AiRun.batch_id == bid, AiRun.conversation_id.in_(allowed), AiRun.intent == intent,
    ).order_by(Message.created_at.desc(), AiRun.id).offset((page-1)*10).limit(11)).all()
    ids = [run.id for run, _ in rows[:10]]
    links = {run_id + "-AI": run_id for run_id in ids}
    for details in db.scalars(select(AuditLog.details).where(
            AuditLog.batch_id == bid, AuditLog.action_type == "send_reply", AuditLog.result == "succeeded",
            AuditLog.details["run_id"].as_string().in_(ids))):
        if details.get("message_id"):
            links[details["message_id"]] = details["run_id"]
    sent = {links[m.id]: m for m in db.scalars(select(Message).where(
        Message.batch_id == bid, Message.conversation_id.in_(allowed), Message.direction == "outbound",
        Message.id.in_(links)).order_by(Message.created_at, Message.id))}
    # The same reference can have different snapshots at retrieval and at send time.
    quotes = defaultdict(dict)
    sent_quotes = defaultdict(dict)
    if ids and "knowledge:read" in actor.grants and "trace:read" in actor.grants:
        outbound_ids = [message.id for message in sent.values()]
        stmt = select(KnowledgeCitation, MessageKnowledgeRef.outbound_message_id).outerjoin(
            MessageKnowledgeRef,
        ).where(
            KnowledgeCitation.batch_id == bid, KnowledgeCitation.purpose == "customer",
            KnowledgeCitation.run_id.in_(ids) | MessageKnowledgeRef.outbound_message_id.in_(outbound_ids),
        )
        for citation, message_id in db.execute(stmt):
            if citation.run_id in ids:
                quotes[citation.run_id][citation.reference] = citation.quote_snapshot
            if message_id in outbound_ids:
                sent_quotes[message_id][citation.reference] = citation.quote_snapshot
    items = []
    for run, question in rows[:10]:
        outbound = sent.get(run.id)
        if outbound and outbound.conversation_id != run.conversation_id:
            outbound = None
        items.append({"run_id": run.id, "conversation_id": run.conversation_id, "question": question,
                      "quotes": quotes[run.id], "final_quotes": sent_quotes[outbound.id] if outbound else {},
                      **({"cost": {"currency": "CNY", **_cost(run)}} if "cost:read" in actor.grants else {}),
                      "original": run.original_reply_draft, "references": run.evidence_refs,
                      "final_references": outbound.evidence_refs if outbound else [],
                      "route": run.route, "state": run.state, "trace_id": run.trace_id,
                      "delivery": outbound.status if outbound else None,
                      "final": outbound.content if outbound else None})
    return {"items": items, "has_next": len(rows) > 10, "page": page}
