from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.policy import batch_clock, batch_policy
from app.core.timezone import shanghai_time
from app.db.models import (
    DemoBatch,
    InventorySnapshot,
)


def query_stock(db: Session, batch: DemoBatch, entities: dict) -> tuple[dict, str | None]:
    row = db.scalar(
        select(InventorySnapshot)
        .where(
            InventorySnapshot.batch_id == batch.id,
            InventorySnapshot.product_id == entities["product_id"],
            InventorySnapshot.color_code == entities["color_code"],
        )
        .order_by(InventorySnapshot.updated_at.desc())
        .limit(1)
    )
    max_age = batch_policy(batch).get("stock_max_age_minutes", 30)
    if row is None:
        result: dict[str, object] = {"kind": "stock", "status": "not_found"}
    elif batch.configuration.get("evaluation_fault") == "stock_timeout":
        result = {"kind": "stock", "status": "timeout"}
    elif row.updated_at < batch_clock(batch) - timedelta(minutes=max_age):
        result = {"kind": "stock", "status": "stale"}
    else:
        updated_at = shanghai_time(row.updated_at)
        result = {
            "kind": "stock",
            "status": "ok",
            "available_quantity": str(row.available_quantity),
            "updated_at": updated_at.isoformat(),
        }
        reference = (
            f"inventory:{entities['product_id']}:{entities['color_code']}:{updated_at.isoformat()}"
        )
        return result, reference
    return result, None
