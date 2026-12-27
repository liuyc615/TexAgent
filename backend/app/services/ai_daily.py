"""Manager-only daily metrics. Attribute retries and model usage to the inbound message."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal
from math import ceil
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import AiRun, Conversation, CustomerFeedback, Message, TraceEvent
from app.dependencies.auth import Actor
from app.services.authorization import conversation_filter


BEIJING = ZoneInfo("Asia/Shanghai")


def outcome(run: AiRun, trace: dict) -> str:
    """Use recorded outcomes only. A review, fallback or failed send alone is not a miss."""
    compose = trace.get("compose", {})
    if run.state == "running":
        return "unknown"
    if run.route in {"clarify", "handoff", "human_only"}:
        return "normal"
    query = trace.get("query", {})
    results = query.get("results", [])
    risk = trace.get("risk_check", {}).get("reason_code")
    if run.intent == "stock" and (risk in {"STOCK_STALE", "STOCK_NOT_FOUND", "STOCK_TIMEOUT"}
            or any(r.get("kind") == "stock" and r.get("status") in {"stale", "not_found", "timeout"}
                   for r in results)):
        return "business"
    if run.intent == "order" and any(r.get("kind") == "order" and r.get("status") == "unavailable"
                                     for r in results):
        return "business"
    if run.intent == "spec":
        knowledge = query.get("knowledge") or {}
        fields = set(knowledge.get("requested_fields", []))
        unavailable = set(knowledge.get("missing_fields", []) + knowledge.get("conflict_fields", []))
        if risk == "NO_EVIDENCE" or knowledge.get("reason_code") == "NO_EVIDENCE" or (
                fields and fields <= unavailable):
            return "knowledge"
    draft = compose.get("draft_created", bool(run.original_reply_draft))
    if not draft and (run.state == "failed" or compose.get("reason_code") == "MODEL_FALLBACK"):
        return "system"
    if draft or (run.route == "auto" and run.state == "succeeded"):
        return "normal"
    return "unknown"


def cost_parts(call: dict, cached: int) -> list[Decimal] | None:
    prices = call.get("price_snapshot") or {}
    amounts = [int(call.get("input_tokens") or 0) - cached, cached, int(call.get("output_tokens") or 0)]
    parts = []
    for amount, kind in zip(amounts, ("input", "cached_input", "output")):
        price = prices.get(kind + "_cny_per_million")
        if amount and price is None:
            return None
        parts.append(Decimal(str(price or 0)) * amount / 1_000_000)
    return parts


@dataclass
class Day:
    outcomes: Counter = field(default_factory=Counter)
    conversations: set = field(default_factory=set)
    timings: list = field(default_factory=list)
    ratings: Counter = field(default_factory=Counter)
    calls: int = 0
    usage_unknown: int = 0
    unpriced: int = 0
    legacy: int = 0
    tokens: list = field(default_factory=lambda: [0, 0, 0])
    fees: list = field(default_factory=lambda: [Decimal(0)] * 3)
    estimated: Decimal = Decimal(0)
    priced: int = 0

    def add(self, run: AiRun, trace: dict):
        result = outcome(run, trace)
        self.outcomes[result] += 1
        self.conversations.add(run.conversation_id)
        if run.duration_ms > 0 and run.state != "running":
            self.timings.append(run.duration_ms)

        metadata = run.model_metadata or {}
        calls = [c for c in metadata.get("calls", []) if c.get("attempted")]
        self.calls += len(calls)
        cached = 0
        for call in calls:
            if not call.get("usage_known"):
                self.usage_unknown += 1
                continue
            hit = max(0, min(int(call.get("input_tokens") or 0), int(call.get("cached_input_tokens") or 0)))
            cached += hit
            if metadata.get("currency") == "CNY" and call.get("estimated_cost_cny") is not None:
                parts = cost_parts(call, hit)
                if parts is not None:
                    self.fees = [a + b for a, b in zip(self.fees, parts)]
        cached = min(cached, run.input_tokens)
        self.tokens[0] += run.input_tokens - cached
        self.tokens[1] += cached
        self.tokens[2] += run.output_tokens
        if metadata.get("currency") != "CNY":
            self.legacy += max(len(calls), int(bool(run.estimated_cost)))
            return
        self.unpriced += max(int(metadata.get("unpriced_call_count", 0)),
                             len(calls) if run.estimated_cost_cny is None else 0,
                             sum(c.get("estimated_cost_cny") is None for c in calls))
        if run.estimated_cost_cny is not None:
            self.estimated += run.estimated_cost_cny
            self.priced += sum(c.get("estimated_cost_cny") is not None for c in calls)

    def export(self, day):
        samples = sorted(self.timings)
        reasons = {k: self.outcomes[k] for k in ("knowledge", "business", "system")}
        no_price = (self.legacy or self.unpriced) and not self.priced and not self.estimated
        no_usage = self.usage_unknown and not sum(self.tokens) and self.calls == self.usage_unknown
        return {
            "date": day, "messages": self.outcomes.total(), "conversations": len(self.conversations),
            "unanswered": sum(reasons.values()), "reasons": reasons, "unknown": self.outcomes["unknown"],
            "timed": len(samples), "duration_ms": sum(samples),
            "p95_ms": samples[ceil(len(samples) * .95) - 1] if samples else None,
            "calls": self.calls, "usage_unknown": self.usage_unknown,
            "unpriced": self.unpriced, "legacy_usd": self.legacy,
            "tokens": None if no_usage else self.tokens,
            "estimated_cny": None if no_price else str(self.estimated),
            "cost_parts_cny": [str(v) for v in self.fees] if not no_price and sum(self.fees) == self.estimated else None,
            "ratings": [self.ratings[score] for score in range(1, 6)],
        }


def daily_report(db: Session, actor: Actor, days: int) -> dict:
    bid = actor.batch.id
    allowed = select(Conversation.id).where(Conversation.batch_id == bid, conversation_filter(actor))
    inbound = [Message.batch_id == bid, Message.direction == "inbound", Message.conversation_id.in_(allowed)]
    human_only = select(TraceEvent.run_id).where(
        TraceEvent.batch_id == bid, TraceEvent.node == "compose",
        TraceEvent.output_summary["model_skipped"].as_string() == "human_owned")
    eligible = [AiRun.batch_id == bid, AiRun.conversation_id.in_(allowed), AiRun.id.not_in(human_only)]
    feedback = [CustomerFeedback.batch_id == bid,
                CustomerFeedback.conversation_id.in_(select(AiRun.conversation_id).where(*eligible))]
    latest = [actor.batch.clock_now, db.scalar(select(func.max(Message.created_at)).where(*inbound)),
              db.scalar(select(func.max(CustomerFeedback.created_at)).where(*feedback))]
    end = max(t for t in latest if t).astimezone(BEIJING).date()
    start = end - timedelta(days=days - 1)
    since = datetime.combine(start, time.min, BEIJING)
    until = datetime.combine(end + timedelta(days=1), time.min, BEIJING)
    buckets = {start + timedelta(days=i): Day() for i in range(days)}
    runs = select(AiRun, Message.created_at).join_from(
        AiRun, Message, (Message.id == AiRun.message_id) & (Message.conversation_id == AiRun.conversation_id)
    ).where(*inbound, *eligible, Message.created_at >= since, Message.created_at < until)
    events = select(TraceEvent.run_id, TraceEvent.node, TraceEvent.output_summary).where(
        TraceEvent.batch_id == bid, TraceEvent.run_id.in_(runs.with_only_columns(AiRun.id)),
        TraceEvent.node.in_(("query", "risk_check", "compose"))
    ).order_by(TraceEvent.run_id, TraceEvent.sequence_no)
    traces = defaultdict(dict)
    for run_id, node, output in db.execute(events):
        traces[run_id][node] = output or {}
    for run, at in db.execute(runs.execution_options(yield_per=100)):
        buckets[at.astimezone(BEIJING).date()].add(run, traces[run.id])
    for at, score in db.execute(select(CustomerFeedback.created_at, CustomerFeedback.rating).where(
            *feedback, CustomerFeedback.created_at >= since, CustomerFeedback.created_at < until)):
        buckets[at.astimezone(BEIJING).date()].ratings[score] += 1
    return {"batch_id": bid, "timezone": BEIJING.key, "currency": "CNY",
            "items": [bucket.export(day) for day, bucket in buckets.items()]}
