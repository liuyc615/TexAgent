import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from threading import Event, Thread
import asyncio
from typing import Any

from fastapi import Depends, FastAPI, Request
from app.dependencies.auth import current_actor
from fastapi.exceptions import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.auth import router as auth_router
from app.api.users import router as user_router
from app.api.health import router as health_router
from app.api.evaluations import router as evaluations_router
from app.api.eval_center import router as center_router
from app.api.eval_operations import router as operations_router
from app.services.eval_jobs import wake, worker
from app.services.model_warmup import initial_state, retrieval_defaults, warmup
from app.api.agent import router as agent_router
from app.api.demo import router as demo_router
from app.api.knowledge_management import jobs_router as knowledge_jobs_router
from app.api.knowledge_management import router as knowledge_management_router
from app.api.knowledge_imports import router as knowledge_import_router
from app.api.human import router as human_router
from app.api.analytics import router as analytics_router
from app.api.ticket_attachments import router as ticket_attachment_router
from app.core.config import get_settings
from app.api.models import router as models_router
from app.core.logging import configure_logging
from app.core.request_id import request_id_var
from app.db import models  # noqa: F401

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger("app.http")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")


@asynccontextmanager
async def lifespan(application: FastAPI):
    logger.info("application started", extra={"mode": settings.ai_mode})
    retrieval = retrieval_defaults(settings)
    models = initial_state(retrieval)
    application.state.retrieval_models = models
    probe = None
    if "warming" in models.values():
        probe = asyncio.create_task(asyncio.to_thread(warmup, retrieval, models))
    thread = None
    if settings.eval_embedded:
        stop = Event()
        thread = Thread(target=worker, args=(stop,), name="eval-worker", daemon=True)
        thread.start()
    else:
        logger.info("using external evaluation worker and scheduler")
    try:
        yield
    finally:
        if thread is not None:
            stop.set()
            wake.set()
            await asyncio.to_thread(thread.join, 5)
        if probe is not None:
            await probe
        logger.info("application stopped")


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="AI-generated demo data only. Mock mode is enabled by default.",
    lifespan=lifespan,
)
# If lifespan is disabled, configured models must never be reported as warmed.
app.state.retrieval_models = initial_state(retrieval_defaults(settings))


@app.middleware("http")
async def request_context(request: Request, call_next: Any):
    if request.headers.get("X-TexAgent-Evaluation") == "mock" and (
        settings.ai_mode != "mock" or settings.reranker_mode != "off" or settings.embedding_mode != "mock"
    ):
        return JSONResponse(status_code=409, content=error_body("MOCK_REQUIRED", "评测需要独立的 Mock 服务"))
    incoming_id = request.headers.get("X-Request-Id", "")
    request_id = incoming_id if REQUEST_ID_PATTERN.fullmatch(incoming_id) else str(uuid.uuid4())
    request.state.request_id = request_id
    token = request_id_var.set(request_id)
    started_at = time.perf_counter()
    try:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Request-Id"] = request_id
        logger.info(
            "request completed",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
            },
        )
        return response
    finally:
        request_id_var.reset(token)


def error_body(
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id or request_id_var.get(),
        }
    }


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {"location": list(error["loc"]), "message": error["msg"], "type": error["type"]}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content=error_body("VALIDATION_ERROR", "请求参数校验失败", {"fields": errors}, request.state.request_id))


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException) -> JSONResponse:
    if isinstance(exc.detail, dict):
        code = str(exc.detail.get("code", "HTTP_ERROR"))
        message = str(exc.detail.get("message", "请求无法处理"))
        details = {key: value for key, value in exc.detail.items() if key not in {"code", "message"}}
    else:
        code, message, details = "HTTP_ERROR", str(exc.detail), {}
    return JSONResponse(status_code=exc.status_code, content=error_body(code, message, details, request.state.request_id), headers=exc.headers)


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled request error", exc_info=exc)
    return JSONResponse(
        status_code=500,
        content=error_body("INTERNAL_ERROR", "服务暂时不可用，请稍后重试", request_id=request.state.request_id),
    )


app.include_router(auth_router, prefix=settings.api_prefix)
app.include_router(user_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])
app.include_router(health_router, prefix=settings.api_prefix)
app.include_router(demo_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])
app.include_router(knowledge_management_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])
app.include_router(knowledge_jobs_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])
app.include_router(knowledge_import_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])
app.include_router(evaluations_router, prefix=settings.api_prefix)
app.include_router(center_router, prefix=settings.api_prefix)
app.include_router(operations_router, prefix=settings.api_prefix)
app.include_router(agent_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])
app.include_router(human_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])
app.include_router(analytics_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])
app.include_router(ticket_attachment_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])

app.include_router(models_router, prefix=settings.api_prefix, dependencies=[Depends(current_actor)])
