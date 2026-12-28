from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.timezone import SHANGHAI
from app.db.models import ModelBudgetReservation
from app.db.session import SessionLocal

WINDOW_DAYS = 30
_LOCK_ID = 202612270027


def reserve(run_id: str, message_limit: Decimal | None, rolling_limit: Decimal | None) -> tuple[Decimal, str | None]:
    if message_limit is None or rolling_limit is None:
        return Decimal(0), "BUDGET_NOT_CONFIGURED"
    try:
        with SessionLocal.begin() as db:
            db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _LOCK_ID})
            cutoff = datetime.now(SHANGHAI) - timedelta(days=WINDOW_DAYS)
            used = db.scalar(select(func.coalesce(func.sum(ModelBudgetReservation.amount_cny), 0)).where(
                ModelBudgetReservation.created_at >= cutoff,
            )) or Decimal(0)
            if used + message_limit > rolling_limit:
                return Decimal(0), "BUDGET_EXCEEDED"
            db.add(ModelBudgetReservation(run_id=run_id, amount_cny=message_limit))
        return message_limit, None
    except SQLAlchemyError:
        return Decimal(0), "BUDGET_RESERVATION_UNAVAILABLE"


def finalize(run_id: str, calls: list[dict[str, object]]) -> None:
    attempted = [call for call in calls if call.get("attempted")]
    if not attempted:
        actual = Decimal(0)
    elif any(call.get("estimated_cost_cny") is None for call in attempted):
        actual = None
    else:
        actual = sum((Decimal(str(call["estimated_cost_cny"])) for call in attempted), Decimal(0))
    try:
        with SessionLocal.begin() as db:
            db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _LOCK_ID})
            reservation = db.scalar(select(ModelBudgetReservation).where(
                ModelBudgetReservation.run_id == run_id,
            ).with_for_update())
            if reservation is not None:
                if actual is not None:
                    reservation.amount_cny = actual
                reservation.finalized_at = datetime.now(SHANGHAI)
    except SQLAlchemyError:
        # An unresolved reservation remains at its conservative amount.
        return


def snapshot(rolling_limit: Decimal | None) -> dict[str, object]:
    cutoff = datetime.now(SHANGHAI) - timedelta(days=WINDOW_DAYS)
    try:
        with SessionLocal() as db:
            used = db.scalar(select(func.coalesce(func.sum(ModelBudgetReservation.amount_cny), 0)).where(
                ModelBudgetReservation.created_at >= cutoff,
            )) or Decimal(0)
    except SQLAlchemyError:
        return {"rolling_budget_status": "unavailable", "rolling_budget_used_cny": None,
                "rolling_budget_remaining_cny": None}
    return {
        "rolling_budget_status": "configured" if rolling_limit is not None else "unconfigured",
        "rolling_budget_used_cny": str(used),
        "rolling_budget_remaining_cny": str(max(Decimal(0), rolling_limit - used)) if rolling_limit is not None else None,
    }
