# 紫荆莲AI律所 — 魔搭创空间单容器自包含镜像（FastAPI + SPA + PG16/pgvector + Redis + S3 + Celery）
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    WEB_DIST_DIR=/app/web_dist \
    OTEL_ENABLED=false \
    LOG_FILE_ENABLED=false

WORKDIR /app

RUN if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
      sed -i 's|deb.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list.d/debian.sources; \
    fi \
    && apt-get update && apt-get install -y --no-install-recommends \
      bash curl ca-certificates procps \
      postgresql postgresql-contrib \
      redis-server \
      tesseract-ocr tesseract-ocr-chi-sim fonts-wqy-zenhei \
    && PG_VER="$(ls /usr/share/postgresql | head -1)" \
    && apt-get install -y --no-install-recommends "postgresql-${PG_VER}-pgvector" \
    && rm -rf /var/lib/apt/lists/*

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
COPY pyproject.toml README.md ./
COPY backend backend
COPY orchestrator orchestrator
COPY worker worker
COPY alembic alembic
COPY alembic.ini .
RUN pip install --upgrade pip -i ${PIP_INDEX_URL} \
    && pip install --no-cache-dir . -i ${PIP_INDEX_URL} \
    && pip install --no-cache-dir "moto[server]>=5.0,<6" -i ${PIP_INDEX_URL}

COPY web_dist/ ./web_dist/
RUN test -f /app/web_dist/index.html

COPY deploy/modelscope/entrypoint.sh /usr/local/bin/space-entrypoint.sh
COPY deploy/modelscope/s3_server.py ./s3_server.py
COPY deploy/modelscope/bootstrap.py ./bootstrap_ms.py
COPY deploy_version.txt ./deploy_version.txt
RUN chmod +x /usr/local/bin/space-entrypoint.sh \
    && mkdir -p /app/audit_anchors /app/logs

EXPOSE 7860
ENTRYPOINT ["/usr/local/bin/space-entrypoint.sh"]
