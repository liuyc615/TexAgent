import hashlib
import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.timezone import TIME_ZONE, parse_time, shanghai_time
from app.core.config import get_settings
from app.db.models import (
    Contact,
    ContactIdentity,
    Conversation,
    Customer,
    CustomerOrder,
    DemoBatch,
    IdempotencyRecord,
    InventorySnapshot,
    KnowledgeDocument,
    KnowledgeVersion,
    Message,
    Product,
    Ticket,
    User,
)
from app.schemas import CreateBatchRequest

logger = logging.getLogger(__name__)


def load_template() -> dict[str, Any]:
    settings = get_settings()
    template_path = Path(settings.demo_template_path)
    if not template_path.is_absolute():
        template_path = Path(__file__).resolve().parents[3] / template_path
    try:
        payload = json.loads(template_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "DEMO_TEMPLATE_UNAVAILABLE", "message": "数据模板不可读取"},
        ) from exc
    validate_template(payload)
    return payload


def validate_template(payload: dict[str, Any]) -> None:
    if payload.get("synthetic") is not True:
        raise HTTPException(
            status_code=422,
            detail={"code": "REAL_DATA_REJECTED", "message": "只能导入符合要求的内置数据模板"},
        )
    if payload.get("template_id") != "TEXTILE-DEMO-01":
        raise HTTPException(
            status_code=422,
            detail={"code": "TEMPLATE_ID_UNSUPPORTED", "message": "数据模板标识不匹配"},
        )

    checks = (
        ("users", "id"),
        ("customers", "id"),
        ("contacts", "id"),
        ("products", "id"),
        ("orders", "id"),
        ("scenarios", "scenario_id"),
    )
    for collection, key in checks:
        entries = payload.get(collection)
        if not isinstance(entries, list):
            raise HTTPException(status_code=422, detail={"code": "TEMPLATE_INVALID", "message": f"模板字段 {collection} 必须是列表"})
        ids = [entry.get(key) for entry in entries]
        if any(not item for item in ids) or len(ids) != len(set(ids)):
            raise HTTPException(status_code=422, detail={"code": "TEMPLATE_DUPLICATE_ID", "message": f"模板字段 {collection} 存在空或重复 ID"})

    customers = {item["id"] for item in payload["customers"]}
    users = {item["id"] for item in payload["users"]}
    contacts = {item["id"] for item in payload["contacts"]}
    products = {item["id"] for item in payload["products"]}
    orders = {item["id"] for item in payload["orders"]}
    scenarios = {item["scenario_id"] for item in payload["scenarios"]}
    for contact in payload["contacts"]:
        if contact.get("customer_id") not in customers:
            raise HTTPException(status_code=422, detail={"code": "TEMPLATE_BROKEN_REFERENCE", "message": "联系人客户引用无效"})
        for identity in contact.get("identities", []):
            if not all(identity.get(key) for key in ("channel", "account", "external_id")):
                raise HTTPException(status_code=422, detail={"code": "TEMPLATE_INVALID_IDENTITY", "message": "渠道身份字段不完整"})
    for item in payload["orders"]:
        if item.get("customer_id") not in customers or item.get("product_id") not in products:
            raise HTTPException(status_code=422, detail={"code": "TEMPLATE_BROKEN_REFERENCE", "message": "订单关联无效"})
    for item in payload["inventory"]:
        if item.get("product_id") not in products or float(item.get("available_quantity", -1)) < 0:
            raise HTTPException(status_code=422, detail={"code": "TEMPLATE_INVALID_INVENTORY", "message": "库存产品或可用数量无效"})
        parse_time(item["updated_at"])
    for item in payload["knowledge"] + payload.get("knowledge_history", []):
        if item.get("product_id") is not None and item.get("product_id") not in products:
            raise HTTPException(status_code=422, detail={"code": "TEMPLATE_BROKEN_REFERENCE", "message": "知识产品引用无效"})
    for item in payload["history"]:
        if item.get("contact_id") not in contacts or item.get("agent_id") not in users:
            raise HTTPException(status_code=422, detail={"code": "TEMPLATE_BROKEN_REFERENCE", "message": "历史工单引用无效"})
        if item.get("order_id") and item["order_id"] not in orders:
            raise HTTPException(status_code=422, detail={"code": "TEMPLATE_BROKEN_REFERENCE", "message": "历史工单订单引用无效"})
    for item in payload["scenarios"]:
        parse_time(item["received_at"])
    actors = users | contacts
    for item in payload["actions"]:
        if item.get("scenario_id") not in scenarios or item.get("actor_id") not in actors:
            raise HTTPException(status_code=422, detail={"code": "TEMPLATE_BROKEN_REFERENCE", "message": "操作引用无效"})


def _insert_template(db: Session, batch: DemoBatch, payload: dict[str, Any], *, include_operational_fixtures: bool = True) -> None:
    batch_id = batch.id
    db.add_all(
        [
            User(batch_id=batch_id, **entry)
            for entry in payload["users"]
        ]
    )
    db.add_all([Customer(batch_id=batch_id, **entry) for entry in payload["customers"]])
    db.flush()
    db.add_all(
        [
            Contact(batch_id=batch_id, id=item["id"], customer_id=item["customer_id"], display_name=item["display_name"])
            for item in payload["contacts"]
        ]
    )
    db.flush()
    for contact in payload["contacts"]:
        db.add_all(
            [
                ContactIdentity(
                    batch_id=batch_id,
                    contact_id=contact["id"],
                    channel=item["channel"],
                    account=item["account"],
                    external_id=item["external_id"],
                )
                for item in contact.get("identities", [])
            ]
        )
    db.add_all([Product(batch_id=batch_id, **entry) for entry in payload["products"]])
    db.flush()
    db.add_all(
        [
            InventorySnapshot(
                batch_id=batch_id,
                product_id=item["product_id"],
                color_code=item["color_code"],
                available_quantity=item["available_quantity"],
                updated_at=parse_time(item["updated_at"]),
            )
            for item in payload["inventory"]
        ]
    )
    db.flush()
    db.add_all(
        [
            CustomerOrder(
                batch_id=batch_id,
                **{**item, "estimated_date": date.fromisoformat(item["estimated_date"]) if item["estimated_date"] else None},
            )
            for item in payload["orders"]
        ]
    )
    db.flush()

    documents: dict[str, str] = {}
    from app.services.specifications import extract
    versions = payload["knowledge"] + payload.get("knowledge_history", [])
    for item in versions:
        documents.setdefault(item["id"], item["title"])
    db.add_all([KnowledgeDocument(batch_id=batch_id, id=doc_id, title=title) for doc_id, title in documents.items()])
    db.flush()
    db.add_all(
        [
            KnowledgeVersion(
                batch_id=batch_id,
                id=f"{item['id']}@{item['version']}",
                document_id=item["id"], title_snapshot=item["title"], source_type="template",
                index_state="ready" if item["status"] == "published" else "pending",
                **({"category": "spec", "facts": extract(item["body"]), "trust_level": "authoritative"}
                   if item["id"] in {"K01", "K02", "K03", "K04", "K05", "K06"}
                   and item["status"] == "published" else {}),
                version=item["version"],
                product_id=item.get("product_id"),
                visibility=item["visibility"],
                status=item["status"],
                valid_from=parse_time(item["valid_from"]),
                valid_to=parse_time(item["valid_to"]) if item.get("valid_to") else None,
                body=item["body"],
            )
            for item in versions
        ]
    )
    db.flush()

    from app.services.model_library import resolve_models
    if batch.purpose == "demo" and resolve_models(db, batch.id, get_settings()).embedding_mode == "local":
        from app.services.knowledge_index import index_published
        index_published(db, batch.id)
        db.flush()

    identity_by_external = {
        (identity["channel"], identity["account"], identity["external_id"]): contact
        for contact in payload["contacts"]
        for identity in contact.get("identities", [])
    }
    if not include_operational_fixtures:
        db.flush()
        return

    for scenario in payload["scenarios"]:
        channel_account = next(item["account"] for item in payload["channels"] if item["channel"] == scenario["channel"])
        matched_contact = identity_by_external.get((scenario["channel"], channel_account, scenario.get("external_id")))
        conversation_status = "pending_agent" if scenario["expected"]["route"] in {"review", "handoff"} else "waiting_customer"
        owner_mode = "pending_takeover" if conversation_status == "pending_agent" else "ai"
        received_at = parse_time(scenario["received_at"])
        db.add(
            Conversation(
                batch_id=batch_id,
                id=scenario["conversation_id"],
                customer_id=matched_contact["customer_id"] if matched_contact else None,
                contact_identity_id=db.scalar(select(ContactIdentity.id).where(
                    ContactIdentity.batch_id == batch_id, ContactIdentity.channel == scenario["channel"],
                    ContactIdentity.account == channel_account, ContactIdentity.external_id == scenario.get("external_id"))),
                contact_id=matched_contact["id"] if matched_contact else None,
                channel=scenario["channel"],
                channel_account=channel_account,
                status=conversation_status,
                owner_mode=owner_mode,
                current_message_version=1,
                last_message_at=received_at,
            )
        )
        db.flush()
        db.add(
            Message(
                batch_id=batch_id,
                id=scenario["message_id"], inbound_seq=1,
                conversation_id=scenario["conversation_id"],
                channel=scenario["channel"],
                channel_account=channel_account,
                source_message_id=scenario["message_id"],
                direction="inbound",
                status="received",
                content=scenario["content"],
                attachment_refs=[],
                created_at=received_at,
            )
        )
        if scenario["expected"]["route"] == "auto":
            db.add(
                Message(
                    batch_id=batch_id,
                    id=f"{scenario['message_id']}-AI",
                    conversation_id=scenario["conversation_id"],
                    channel=scenario["channel"],
                    channel_account=channel_account,
                    source_message_id=None,
                    direction="outbound",
                    status="sent",
                    content=scenario["expected"]["reply_draft"],
                    attachment_refs=[],
                    created_at=received_at,
                )
            )
    for item in payload["history"]:
        contact = next(contact for contact in payload["contacts"] if contact["id"] == item["contact_id"])
        customer_text = item["customer_text"]
        db.add(
            Ticket(
                batch_id=batch_id,
                id=item["id"],
                conversation_id=item["conversation_id"],
                message_id=item["message_id"],
                customer_id=contact["customer_id"],
                contact_id=item["contact_id"],
                order_id=item.get("order_id"),
                channel=item["channel"],
                customer_text=customer_text,
                agent_id=item["agent_id"],
                priority=item["priority"],
                status=item["status"],
                assigned_to=item.get("assigned_to"),
                sla_due_at=parse_time(item["created_at"]) + timedelta(hours=24),
                created_at=parse_time(item["created_at"]),
                source_type="fixture",
            )
        )
    db.flush()


def create_batch(db: Session, request: CreateBatchRequest, idempotency_key: str, *, creator: str = "system", commit: bool = True) -> tuple[DemoBatch, bool]:
    if request.mode == "live":
        raise HTTPException(
            status_code=409,
            detail={"code": "LIVE_MODE_NOT_CONFIGURED", "message": "当前批次仅支持本地规则模式"},
        )
    payload = load_template()
    request_hash = hashlib.sha256(request.model_dump_json().encode("utf-8")).hexdigest()
    existing = db.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.operation == "create_demo_batch",
            IdempotencyRecord.key == idempotency_key,
        )
    )
    if existing:
        if existing.request_hash != request_hash:
            raise HTTPException(status_code=409, detail={"code": "IDEMPOTENCY_KEY_REUSED", "message": "幂等键已用于不同请求"})
        batch = db.get(DemoBatch, UUID(existing.resource_id))
        if batch is None:
            raise HTTPException(status_code=409, detail={"code": "IDEMPOTENCY_RESOURCE_MISSING", "message": "幂等记录对应的批次不存在"})
        return batch, True

    batch = DemoBatch(
        id=uuid4(),
        template_id=request.template_id,
        mode=request.mode,
        purpose=request.purpose,
        is_synthetic=True,
        initial_time=parse_time(payload["initial_time"]),
        timezone=TIME_ZONE,
        status="active",
        created_by=creator,
        configuration={"policy": payload["policy"], "schema_version": payload["schema_version"]},
    )
    try:
        db.add(batch)
        db.flush([batch])
        _insert_template(db, batch, payload, include_operational_fixtures=request.purpose != "evaluation")
        db.add(
            IdempotencyRecord(
                operation="create_demo_batch",
                key=idempotency_key,
                request_hash=request_hash,
                resource_id=str(batch.id),
            )
        )
        db.flush()
        if commit:
            db.commit()
    except IntegrityError as exc:
        db.rollback()
        logger.exception("demo batch import integrity failure")
        existing = db.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.operation == "create_demo_batch",
                IdempotencyRecord.key == idempotency_key,
            )
        )
        if existing and existing.request_hash == request_hash:
            prior_batch = db.get(DemoBatch, UUID(existing.resource_id))
            if prior_batch:
                return prior_batch, True
        raise HTTPException(status_code=409, detail={"code": "BATCH_IMPORT_CONFLICT", "message": "批次创建冲突，请检查模板或幂等键"}) from exc
    except Exception:
        db.rollback()
        logger.exception("demo batch import failed")
        raise
    return batch, False


def batch_response(batch: DemoBatch) -> dict[str, Any]:
    return {
        "batch_id": batch.id,
        "template_id": batch.template_id,
        "mode": batch.mode,
        "purpose": batch.purpose,
        "initial_time": shanghai_time(batch.initial_time),
        "timezone": TIME_ZONE,
        "clock_now": batch.clock_now, "workspace": batch.policy,
        "synthetic": batch.is_synthetic,
        "status": batch.status,
    }
