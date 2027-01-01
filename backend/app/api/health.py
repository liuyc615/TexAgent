import logging
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.core.config import get_settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Health"])


STARTED_AT = datetime.now(timezone.utc).isoformat()


@router.get("/health/version", summary="运行构建和本地开发源码一致性")
def version(request: Request, response: Response) -> dict:
    from app.services.eval_center import BUILD, workspace_hash

    response.headers["Cache-Control"] = "no-store"
    development = get_settings().app_env == "development"
    source = workspace_hash() if development else BUILD
    return {
        "build": BUILD, "source_build": source, "up_to_date": BUILD == source,
        "started_at": STARTED_AT, "environment": get_settings().app_env,
        "workflow": "unified",
        "managed": development and os.environ.get("TEXAGENT_MANAGED_DEV") == "1",
        "reload_pending": getattr(request.app.state, "reload_pending", False),
    }


@router.get("/health/live", summary="进程存活检查")
def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready", summary="数据库与本地检索模型就绪检查")
def readiness(request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    models = request.app.state.retrieval_models.copy()
    database = "available"
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        logger.warning("database readiness check failed")
        database = "unavailable"
    ready = database == "available" and all(value in ("ready", "skipped") for value in models.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if ready else "not_ready", "database": database, **models}


@router.get("/health/evaluation", summary="核对离线评测模式")
def evaluation_mode() -> dict:
    cfg = get_settings()
    return {"ai_mode": cfg.ai_mode, "reranker_mode": cfg.reranker_mode,
            "embedding_mode": cfg.embedding_mode, "knowledge_top_k": cfg.knowledge_top_k}
