FROM python:3.12-slim AS build
WORKDIR /srv
RUN pip install --no-cache-dir uv==0.13.8
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/
RUN uv sync --frozen --no-dev --no-install-workspace --package backend --extra local-onnx-embeddings
RUN /srv/.venv/bin/python -c "import importlib.util, onnxruntime, transformers; assert importlib.util.find_spec('torch') is None"

FROM python:3.12-slim
WORKDIR /srv/backend
ENV PATH="/srv/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=build /srv/.venv /srv/.venv
COPY backend/alembic.ini ./
COPY backend/migrations migrations/
COPY backend/app app/
COPY samples/ /srv/samples/
COPY backend/models/bge-small-zh-v1.5/config.json models/bge-small-zh-v1.5/config.json
COPY backend/models/bge-small-zh-v1.5/model.onnx models/bge-small-zh-v1.5/model.onnx
COPY backend/models/bge-small-zh-v1.5/special_tokens_map.json models/bge-small-zh-v1.5/special_tokens_map.json
COPY backend/models/bge-small-zh-v1.5/tokenizer_config.json models/bge-small-zh-v1.5/tokenizer_config.json
COPY backend/models/bge-small-zh-v1.5/vocab.txt models/bge-small-zh-v1.5/vocab.txt
USER 10001:10001
RUN python -c "from app.main import app; from app.celery_app import celery_app; from app.agent.delivery import record_delivery"
RUN python -c "from app.core.config import Settings; from app.services.embeddings import encode_texts; s=Settings(_env_file=None, embedding_mode='local', embedding_model_path='/srv/backend/models/bge-small-zh-v1.5'); v=encode_texts(['TexAgent 镜像内向量推理验证'], s); assert v and len(v[0]) == 512"
