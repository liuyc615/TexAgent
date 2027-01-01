import hashlib
import json
from datetime import timedelta

from sqlalchemy import func, select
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


def query_colors(db: Session, batch: DemoBatch, product: str, mode: str) -> dict:
    """Read only the latest snapshot per color in this batch, with no per-color queries."""
    now = batch_clock(batch)
    cutoff = now - timedelta(minutes=batch_policy(batch).get("stock_max_age_minutes", 30))
    result = dict(kind="colors", product_id=product, mode=mode, codes=[], quantities={}, stale=[])
    if batch.configuration.get("evaluation_fault") == "stock_timeout":
        return dict(result, status="timeout")
    snapshot = InventorySnapshot
    ranked = (
        select(
            snapshot.color_code, snapshot.updated_at, snapshot.available_quantity,
            func.row_number().over(
                partition_by=snapshot.color_code, order_by=snapshot.updated_at.desc()
            ).label("rank"),
        )
        .where(snapshot.batch_id == batch.id, snapshot.product_id == product)
        .subquery()
    )
    rows = db.execute(
        select(ranked.c.color_code, ranked.c.updated_at, ranked.c.available_quantity)
        .where(ranked.c.rank == 1)
        .order_by(ranked.c.color_code)
    ).all()
    if not rows:
        return dict(result, status="not_found")
    for code, updated, quantity in rows:
        result["codes"].append(code)
        if mode == "recorded":
            continue
        if not cutoff <= updated <= now:
            result["stale"].append(code)
        elif mode == "quantities" or quantity > 0:
            result["quantities"][code] = str(quantity)
    digest = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return dict(result, status="ok", reference=f"colors:{product}:{mode}:{digest}")


def color_reply(result: dict) -> str:
    product = result["product_id"]
    if result["status"] == "timeout":
        return f"{product} 的色号查询超时，需由客服核实。"
    if result["status"] == "not_found":
        return f"暂未查到 {product} 的色号记录，需由客服核对色卡。"
    if result["mode"] == "recorded":
        codes = "、".join(result["codes"])
        return f"{product} 的库存记录中有以下色号：{codes}。完整色卡和当前现货情况需另行确认。"
    quantities = result["quantities"]
    if result["mode"] == "available":
        answer = ("有现货的色号为 " + "、".join(quantities)) if quantities else "暂未查到可确认有现货的色号"
    else:
        answer = "、".join(f"{code} 可用 {qty} 米" for code, qty in quantities.items()) or "暂无可核实的库存数量"
    reply = f"{product}：{answer}。"
    if result["stale"]:
        reply += "、".join(result["stale"]) + " 的库存记录不在有效期内，需重新核实。"
    return reply
