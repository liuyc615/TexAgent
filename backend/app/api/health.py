import logging

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.core.config import get_settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Health"])


@router.get("/health/live", summary="进程存活检查")
def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready", summary="应用和数据库就绪检查")
def readiness(response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        logger.warning("database readiness check failed")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not_ready", "database": "unavailable"}
    return {"status": "ready", "database": "available"}


@router.get("/health/evaluation", summary="核对离线评测模式")
def evaluation_mode() -> dict:
    cfg = get_settings()
    return {"ai_mode": cfg.ai_mode, "reranker_mode": cfg.reranker_mode,
            "embedding_mode": cfg.embedding_mode, "knowledge_top_k": cfg.knowledge_top_k}
