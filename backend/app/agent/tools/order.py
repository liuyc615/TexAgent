from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.state import WorkflowState
from app.db.models import CustomerOrder


def query_order(db: Session, state: WorkflowState, entities: dict) -> tuple[dict, dict]:
    """Return order evidence and any verified bindings for subsequent steps."""
    batch = state["batch"]
    conversation = state["conversation"]
    order = (
        db.scalar(
            select(CustomerOrder).where(
                CustomerOrder.batch_id == batch.id,
                CustomerOrder.id == entities["order_id"],
                CustomerOrder.customer_id == conversation.customer_id,
            )
        )
        if conversation.customer_id
        else None
    )
    if not order:
        return {"kind": "order", "status": "unavailable"}, {}
    bindings = {}
    if state.get("order_bindings"):
        bindings = {"product_id": order.product_id, "color_code": order.color_code}
        if any(entities.get(k, v) != v for k, v in bindings.items()):
            return {"kind": "order", "status": "entity_conflict"}, {}
    return {
        "kind": "order",
        "status": "ok",
        "order_id": order.id,
        "stage": order.stage,
        "estimated_date": order.estimated_date.isoformat() if order.estimated_date else None,
    }, bindings
