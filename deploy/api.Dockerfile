FROM python:3.12-slim AS build
WORKDIR /srv
RUN pip install --no-cache-dir uv==0.13.8
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/
RUN uv sync --frozen --no-dev --no-install-workspace

FROM python:3.12-slim
WORKDIR /srv/backend
ENV PATH="/srv/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=build /srv/.venv /srv/.venv
COPY backend/alembic.ini ./
COPY backend/migrations migrations/
COPY backend/app app/
COPY samples/ /srv/samples/
USER 10001:10001
RUN python -c "from app.main import app; from app.celery_app import celery_app; from app.agent.delivery import record_delivery"
