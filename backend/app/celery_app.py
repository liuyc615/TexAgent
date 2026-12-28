from celery import Celery
from app.core.config import get_settings

settings = get_settings()
celery_app = Celery(
    "texagent",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.tasks.knowledge"],
)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Asia/Shanghai",
    enable_utc=False,
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    worker_concurrency=settings.knowledge_task_concurrency,
    task_routes={
        "app.tasks.knowledge.*": {"queue": "knowledge"},
    },
)
