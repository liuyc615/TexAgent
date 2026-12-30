from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.services.ai_options import model_settings


@dataclass(frozen=True)
class WorkflowRuntime:
    """Dependencies scoped to one graph. Never share sessions between requests."""

    db: Session
    force_mock: bool
    resolve: Callable[[UUID | None], Settings]

    def settings_for(self, batch_id: UUID | None, policy: dict) -> Settings:
        return model_settings(self.resolve(batch_id), policy)


def reserved_by(calls: list[dict[str, object]]) -> Decimal:
    return sum(
        (
            Decimal(str(call["budget_reserved_cny"]))
            for call in calls
            if call.get("budget_reserved_cny") is not None
        ),
        Decimal(0),
    )
