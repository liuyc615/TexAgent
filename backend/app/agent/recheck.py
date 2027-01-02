"""Recheck the approved dependency snapshot on confirmation and delivery retry."""

from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select

from app.agent.tools.order import query_order
from app.agent.tools.stock import query_stock
from app.db.models import Conversation, KnowledgeCitation
from app.services.citations import eligible


def verify_dependencies(db, batch, run):
    metadata = run.model_metadata or {}
    meta = metadata.get("execution") or metadata.get("v2") or {}
    if (
        batch.policy.get("auto_paused")
        or (run.context_ref or {}).get("execution_epoch", (run.context_ref or {}).get("v2_epoch", 0))
        != batch.policy.get("execution_epoch", batch.policy.get("v2_epoch", 0))
    ):
        raise HTTPException(
            409, {"code": "WORKFLOW_CHANGED", "message": "工作流已停用，请重新核实"}
        )
    conv = db.get(Conversation, (batch.id, run.conversation_id))
    for dep in meta["dependencies"]:
        if dep["tool"] == "stock":
            row, ref = query_stock(db, batch, dep)
            if (
                not ref
                or ref != dep["reference"]
                or Decimal(row["available_quantity"]) != Decimal(dep["quantity"])
            ):
                raise HTTPException(
                    409,
                    {"code": "STOCK_STALE", "message": "库存条件已变化或过期，请重新查询并审核"},
                )
        elif dep["tool"] == "order":
            row, _ = query_order(
                db, {"batch": batch, "conversation": conv, "order_bindings": ["stock"]}, dep
            )
            if row["status"] != "ok" or (dep["stage"] is not None and row["stage"] != dep["stage"]):
                raise HTTPException(
                    409, {"code": "ORDER_STALE", "message": "无法重新核实订单，请重新查询"}
                )
        else:
            raise HTTPException(409, {"code": "UNKNOWN_DEPENDENCY", "message": "查询依赖已变化"})
    if meta["subjects"]:
        rows = list(
            db.scalars(
                select(KnowledgeCitation).where(
                    KnowledgeCitation.batch_id == batch.id,
                    KnowledgeCitation.run_id == run.id,
                    KnowledgeCitation.draft_used.is_(True),
                )
            )
        )
        if {c.reference for c in rows} != set(meta["subjects"]) or not eligible(
            db, batch, rows, {}, meta["subjects"]
        ):
            raise HTTPException(
                409, {"code": "EVIDENCE_STALE", "message": "草稿引用已失效，请重新核实"}
            )
