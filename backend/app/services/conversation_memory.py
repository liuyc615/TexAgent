"""Short-lived, delivery-confirmed context. Never retain business results."""
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from app.agent.entities import PRODUCT_ALIASES
from app.core.timezone import shanghai_time
from app.db.models import AiRun, Contact, ContactIdentity, Message

PRODUCT = r"(?<![a-zA-Z0-9-])JX-\d{3}(?![a-zA-Z0-9-])"
COLOR = r"(?<![a-zA-Z0-9-])\d{2}-\d{4}(?![a-zA-Z0-9-])"
COLOR_REPLY = re.compile(rf"(?:色号(?:是|为)?|我问的是)?\s*({COLOR})(?:这个色)?[。.!！]?")
FRAGMENT = re.compile(rf"(?:{PRODUCT}|{COLOR}|[请帮我查一下库存还有货吗的色号型是为呢那，。？?、\s])+", re.I)
CHAT = re.compile(r"(?:你好|您好|谢谢|好的|知道了|收到|嗯)[！!。~ ]*")


def stale():
    raise HTTPException(409, {"code": "STALE_CONTEXT", "message": "会话上下文已变化，请刷新并重新确认"})


def valid_identity(db, conv):
    if not conv.contact_identity_id:
        return not conv.contact_id
    return db.scalar(select(ContactIdentity.id).join(Contact, (
        (Contact.batch_id == ContactIdentity.batch_id) & (Contact.id == ContactIdentity.contact_id)
    )).where(
        ContactIdentity.batch_id == conv.batch_id, ContactIdentity.id == conv.contact_identity_id,
        ContactIdentity.channel == conv.channel, ContactIdentity.account == conv.channel_account,
        ContactIdentity.contact_id == conv.contact_id, Contact.customer_id == conv.customer_id,
    )) is not None


def clear(conv):
    conv.conversation_context = {}
    conv.pending_context = {}
    conv.context_version += 1
    conv.context_after_seq = conv.current_message_version


def active(conv, now):
    ctx = conv.conversation_context or {}
    if (not ctx or conv.status == "closed" or conv.owner_mode != "ai"
            or now >= datetime.fromisoformat(ctx["expires_at"])):
        return {}
    return ctx


def view(db, conv, now, run):
    ctx = active(conv, now)
    ref = (run.context_ref or {}) if run else {}
    if (not ref or ref["seq"] != conv.current_message_version
            or ref["seq"] <= conv.context_after_seq or run.state == "invalidated"):
        ref = {}
    if (ctx or ref) and not valid_identity(db, conv):
        ctx, ref = {}, {}
    return {"version": conv.context_version, "active": ctx,
            "inherited": ref.get("inherited", {}), "source_message_id": ref.get("source_message_id"),
            "input_ids": ref.get("input_ids", []), "reason": ref.get("reason"),
            "expires_at": ref.get("expires_at")}


def fragments(db, conv, msg):
    ids = [msg.id]
    if not msg.ingested_at or not FRAGMENT.fullmatch(msg.content) or msg.attachment_refs or not conv.contact_identity_id:
        return msg.content, ids
    rows = db.execute(select(Message, AiRun.state).outerjoin(AiRun, (
        (AiRun.batch_id == Message.batch_id) & (AiRun.message_id == Message.id)
    )).where(Message.batch_id == conv.batch_id, Message.conversation_id == conv.id,
             Message.inbound_seq.between(max(conv.context_after_seq + 1, msg.inbound_seq - 4), msg.inbound_seq - 1)
             ).order_by(Message.inbound_seq.desc()))
    parts = [msg.content]
    for row, state in rows:
        if (state not in {None, "running", "invalidated"} or not row.ingested_at or row.attachment_refs
                or msg.ingested_at - row.ingested_at > timedelta(seconds=3) or not FRAGMENT.fullmatch(row.content)):
            break
        ids.insert(0, row.id)
        parts.insert(0, row.content)
    return "\n".join(parts), ids


def decide(text, ctx, entities):
    """Only pass explicitly selected slots to understand."""
    text = text.strip()
    if CHAT.fullmatch(text):
        return {}, "chat"
    if (len(set(re.findall(PRODUCT, text.upper()))) > 1 or len(set(re.findall(COLOR, text))) > 1
            or re.search(r"(?:不要|不是|排除|别查).*?(?:JX-|\d{2}-)|(?:JX-\d{3}|\d{2}-\d{4})不要", text, re.I)):
        return {}, "ambiguous"
    if re.fullmatch(rf"(?:色号\s*)?{COLOR}", text) and not (
            ctx.get("status") == "waiting_clarification" and "color_code" in ctx["missing_slots"]):
        return {}, "bare_color"
    if not ctx:
        return {}, "empty"
    old = ctx["entities"]
    product, color = entities.get("product_id"), entities.get("color_code")
    if ctx["status"] == "waiting_clarification":
        if (ctx["intent"] == "stock" and product and old.get("product_id")
                and product != old["product_id"] and FRAGMENT.fullmatch(text)):
            return {}, "new_product"
        if not any(entities.get(k) for k in ctx["missing_slots"]):
            return {}, "unrelated"
        if ctx["intent"] == "stock":
            # Only a complete catalog name can fill a missing product. Never
            # merge free-form text or broaden the rapid fragment collector.
            named_product = (
                "product_id" in ctx["missing_slots"]
                and product and PRODUCT_ALIASES.get(text) == product
            )
            color_reply = ("color_code" in ctx["missing_slots"] and COLOR_REPLY.fullmatch(text))
            if not named_product and not color_reply and not FRAGMENT.fullmatch(text):
                return {}, "unrelated"
        elif not re.fullmatch(rf"(?:{PRODUCT}|TX-\d{{8}}-\d{{3}})", text, re.I):
            return {}, "unrelated"
        return {k: v for k, v in old.items() if k not in entities}, "fill"
    if ctx.get("intent") == "spec":
        if not entities and old.get("product_id") and re.fullmatch(
                r"(?:那)?(?:它|这款|这块布|刚才那款)?(?:的)?(?:门幅|幅宽|布幅|克重|成分|材质|耐磨次数|多宽)"
                r"(?:呢|是多少|多少|是多少厘米|是多少克)?[？?。]?", text):
            return {"product_id": old["product_id"]}, "follow"
        return {}, "unrelated"
    if color and not product and re.fullmatch(
            rf"(?:那|换成|换|不对[，, ]*是|改成|再查|还有)\s*{COLOR}\s*(?:呢|还有货吗|有货吗)?[?？。]?", text):
        return {"product_id": old["product_id"]}, "follow"
    if re.fullmatch(r"(?:这个|刚才那个|刚才那款|这款)(?:还有多少|还有货吗|有货吗|库存呢)[？?。]?", text):
        return old.copy(), "follow"
    if product and not color and re.fullmatch(rf"{PRODUCT}[，, ]*颜?色(?:号)?不变[。?？]?", text, re.I):
        return {"color_code": old["color_code"]}, "follow"
    if product and not color and re.fullmatch(rf"{PRODUCT}呢[？?]?", text, re.I):
        return {}, "new_product"
    return {}, "unrelated"


def claim(db, batch, conv, msg, existing, extract):
    now = datetime.now(UTC)
    if existing and (existing.state != "running" or not existing.lease_until or existing.lease_until > now):
        return existing, None, None
    if (batch.status != "active" or conv.status == "closed" or conv.owner_mode not in {"ai", "human_copilot"}
            or (msg.inbound_seq is None and (msg.ingested_at or conv.current_message_version > 1))
            or (msg.inbound_seq is not None and (msg.inbound_seq != conv.current_message_version
                or msg.inbound_seq <= conv.context_after_seq))):
        stale()
    if conv.contact_identity_id and not valid_identity(db, conv):
        stale()
    text, ids = fragments(db, conv, msg)
    if existing:
        # Reuse the original inputs even after the short aggregation window closes.
        if not current(conv, existing.context_ref, batch.clock_now):
            stale()
        ids = existing.context_ref["input_ids"]
        text = "\n".join(db.get(Message, (conv.batch_id, mid)).content for mid in ids)
    ctx = active(conv, batch.clock_now)
    inherited, reason = decide(text, ctx, extract(text))
    ref = {"version": conv.context_version, "seq": conv.current_message_version,
           "identity": str(conv.contact_identity_id), "owner": conv.owner_mode, "input_ids": ids,
           "reason": reason, "inherited": inherited, "ttl": batch.policy.get("context_ttl_minutes", 30),
           "intent": ctx.get("intent") if reason in {"fill", "follow"} else None}
    ref["execution_epoch"]=batch.policy.get("execution_epoch", batch.policy.get("v2_epoch", 0))
    ref["workflow_version"]="unified"
    if ctx.get("status") == "waiting_clarification" and reason == "fill":
        if (ctx.get("execution_epoch", ctx.get("v2_epoch", 0)) == ref["execution_epoch"]
            and not batch.policy.get("auto_paused")
            and COLOR_REPLY.fullmatch(text.strip())):
            ref["resume_task_id"]=ctx["task_id"]
        else:
            ref["frozen_execution"]=True
    if ref["intent"]:
        origins = ctx.get("origins", {})
        ref.update(source_message_id=next((origins[k] for k in inherited if k in origins), ctx["source_message_id"]),
                   expires_at=ctx["expires_at"])
    if len(ids) > 1:
        ref["origins"] = {key: mid for mid in ids
                          for key in extract(db.get(Message, (conv.batch_id, mid)).content)}
    if existing:
        ref = existing.context_ref
    elif (reason != "chat" or ctx.get("status") == "waiting_clarification") and conv.conversation_context:
        conv.conversation_context = {}
        conv.context_version += 1
        ref["version"] = conv.context_version
    run = existing or AiRun(batch_id=batch.id, id=f"AR-{uuid4().hex[:16]}", trace_id=f"TR-{uuid4().hex[:16]}",
                            conversation_id=conv.id, message_id=msg.id, state="running", risk_level="medium", route="review", intent="other")
    run.context_ref = ref
    token = uuid4().hex
    run.execution_token = token
    run.attempt_count = (run.attempt_count or 0) + 1
    run.lease_until = now + timedelta(minutes=3)
    db.add(run)
    db.commit()
    return run, token, text


def current(conv, ref, now):
    return bool(ref and conv.status != "closed" and ref["version"] == conv.context_version
                and ref["seq"] == conv.current_message_version and ref["identity"] == str(conv.contact_identity_id)
                and (not ref.get("expires_at") or now < datetime.fromisoformat(ref["expires_at"])))


def check(db, batch, conv, run):
    if run and run.context_ref and (run.context_ref.get("intent") or execution_metadata(run)) and (not current(conv, run.context_ref, batch.clock_now)
            or (conv.contact_identity_id and not valid_identity(db, conv))):
        stale()


def execution_metadata(run):
    metadata = run.model_metadata or {}
    return metadata.get("execution") or metadata.get("v2") or {}


def bind(outbound, run, inbound, conv):
    ref = run.context_ref
    if not ref:
        return
    data = {"protocol": 1, "run_id": run.id, "draft_version": run.reply_draft_version,
            "inbound_id": inbound.id, **ref, "next": {}}
    outbound.delivery_context = data
    meta=execution_metadata(run)
    if meta:
        if (meta.get("missing_color") and ref["version"]==conv.context_version and conv.contact_identity_id
                and ref["owner"]=="ai" and outbound.content==run.original_reply_draft and run.reply_draft_version==1):
            data["next"]={"status":"waiting_clarification","workflow_version":"unified","task_id":run.id,"execution_epoch":ref.get("execution_epoch",ref.get("v2_epoch",0)),
                "intent":"stock","entities":{"product_id":run.entities["product_id"]},"missing_slots":["color_code"],
                "source_message_id":inbound.id,"outbound_message_id":outbound.id,
                "expires_at":shanghai_time(inbound.created_at+timedelta(minutes=ref["ttl"])).isoformat()}
        return
    if (ref["version"] != conv.context_version or not conv.contact_identity_id or ref["owner"] != "ai" or run.additional_intents
            or outbound.content != run.original_reply_draft or ref["reason"] in {"chat", "ambiguous", "bare_color"}):
        return
    slots = {"stock": ["product_id", "color_code"], "spec": ["product_id"], "order": ["order_id"]}.get(run.intent, [])
    fields = {k: run.entities[k] for k in slots if run.entities.get(k)}
    missing = [k for k in slots if k not in fields]
    if run.route == "clarify" and missing:
        status = "waiting_clarification"
    elif run.intent == "spec" and not missing and run.route == "auto" and any("@" in r for r in run.evidence_refs):
        status = "completed"
    elif run.intent == "stock" and not missing and any(r.startswith("inventory:") for r in run.evidence_refs):
        status = "completed"
    else:
        return
    origins = {k: ref["source_message_id"] if k in ref["inherited"]
               else ref.get("origins", {}).get(k, inbound.id) for k in fields}
    data["next"] = {"status": status, "origins": origins, "intent": run.intent, "entities": fields, "missing_slots": missing,
                    "source_message_id": inbound.id, "outbound_message_id": outbound.id,
                    "expires_at": shanghai_time(inbound.created_at + timedelta(minutes=ref["ttl"])).isoformat()}


def delivered(conv, msg, now):
    data = msg.delivery_context
    if msg.status != "sent" or not current(conv, data, now) or data["reason"] == "chat":
        return
    ctx = data["next"]
    conv.conversation_context = ctx if ctx and now < datetime.fromisoformat(ctx["expires_at"]) else {}
    conv.pending_context = {}
    conv.context_version += 1

def resume_frame(db, state):
    from dataclasses import replace

    from app.agent.planner import RequestFrame, compile_plan, parse_request

    ref = state["memory_ref"]
    conv = state["conversation"]
    task = db.get(AiRun, (conv.batch_id, ref.get("resume_task_id") or ref.get("resume_v2")))
    metadata = execution_metadata(task) if task else {}
    if (not task or task.conversation_id != conv.id or task.state != "succeeded"
            or task.message_id != ref["source_message_id"]
            or not metadata.get("missing_color")
            or not current(conv, ref, state["batch"].clock_now) or not valid_identity(db, conv)):
        return RequestFrame(reason="frozen")
    original = db.get(Message, (conv.batch_id, task.message_id))
    frame = parse_request(original.content)
    if not frame.goals and metadata.get("semantic_goals"):
        from app.agent.semantic import grounded,Proposal
        candidate=Proposal.model_validate(metadata["semantic_goals"])
        frame=grounded(original.content,candidate,state["batch"].policy.get("intent_confidence",0.8))
        if not frame:
            return RequestFrame(reason="frozen")
    if (compile_plan(frame).reason != "missing_color"
            or frame.product != ref.get("inherited", {}).get("product_id")):
        return RequestFrame(reason="frozen")
    reply = COLOR_REPLY.fullmatch(state["message"].content.strip())
    return replace(frame, color=reply[1]) if reply else RequestFrame(reason="frozen")
