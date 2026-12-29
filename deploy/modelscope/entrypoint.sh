#!/usr/bin/env bash
# 魔搭创空间单容器入口：PostgreSQL(+pgvector) + Redis + S3(moto) + Celery + FastAPI/SPA(7860)
set -euo pipefail

cd /app
export PYTHONPATH=/app
export POSTGRES_HOST="${POSTGRES_HOST:-127.0.0.1}"
export POSTGRES_PORT="${POSTGRES_PORT:-5432}"
export POSTGRES_USER="${POSTGRES_USER:-zjl_admin}"
export POSTGRES_DB="${POSTGRES_DB:-zjl_law}"
export REDIS_HOST="${REDIS_HOST:-127.0.0.1}"
export REDIS_PORT="${REDIS_PORT:-6379}"
export MINIO_ENDPOINT="${MINIO_ENDPOINT:-127.0.0.1:9000}"
export MINIO_ACCESS_KEY="${MINIO_ACCESS_KEY:-zjlminio}"
export MINIO_USE_SSL="false"

if [ -z "${SECRET_KEY:-}" ] || [ -z "${POSTGRES_PASSWORD:-}" ] || [ -z "${REDIS_PASSWORD:-}" ] || [ -z "${MINIO_SECRET_KEY:-}" ]; then
  echo "[space] WARN: missing generated password/secret env, generating ephemeral fallback"
  eval "$(python - <<'PY'
import secrets
print(f"export SECRET_KEY={secrets.token_hex(32)}")
print(f"export POSTGRES_PASSWORD={secrets.token_hex(24)}")
print(f"export REDIS_PASSWORD={secrets.token_hex(24)}")
print(f"export MINIO_SECRET_KEY={secrets.token_hex(24)}")
PY
  )"
fi
if [ -z "${FIELD_ENC_KEY:-}" ]; then
  export FIELD_ENC_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
fi

export DATABASE_URL="postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@127.0.0.1:5432/${POSTGRES_DB}"
if [ -f /app/deploy_version.txt ]; then
  export APP_VERSION="$(cat /app/deploy_version.txt | tr -d '\r\n')"
fi

PG_VER="$(ls /etc/postgresql | head -1)"

cleanup() {
  echo "[space] shutting down..."
  kill $(jobs -p) 2>/dev/null || true
  pg_ctlcluster "$PG_VER" main stop -m fast 2>/dev/null || true
}
trap cleanup TERM INT EXIT

echo "[space] starting PostgreSQL cluster $PG_VER"
pg_ctlcluster "$PG_VER" main start || service postgresql start
for i in $(seq 1 30); do
  pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1 && break
  sleep 1
done
su postgres -c "psql -tc \"SELECT 1 FROM pg_roles WHERE rolname='$POSTGRES_USER'\" | grep -q 1 || createuser -s '$POSTGRES_USER'"
su postgres -c "psql -c \"ALTER ROLE $POSTGRES_USER WITH PASSWORD '$POSTGRES_PASSWORD';\""
su postgres -c "psql -tc \"SELECT 1 FROM pg_database WHERE datname='$POSTGRES_DB'\" | grep -q 1 || createdb -O '$POSTGRES_USER' '$POSTGRES_DB'"
su postgres -c "psql -d '$POSTGRES_DB' -c 'CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS \"pgcrypto\";'"

echo "[space] starting Redis"
redis-server --daemonize yes --bind 127.0.0.1 --port 6379 \
  --requirepass "$REDIS_PASSWORD" --save "" --appendonly no --maxmemory 512mb
redis-cli -a "$REDIS_PASSWORD" --no-auth-warning ping | grep -q PONG

echo "[space] starting embedded S3 storage"
python /app/s3_server.py > /tmp/s3.log 2>&1 &
for i in $(seq 1 20); do
  curl -sf -o /dev/null "http://127.0.0.1:9000/" && break
  sleep 1
done

echo "[space] running database migrations"
python -m alembic upgrade head

echo "[space] bootstrapping RBAC and accounts"
python /app/bootstrap_ms.py

echo "[space] starting Celery worker"
celery -A worker.celery_app worker --loglevel=info --concurrency="${CELERY_CONCURRENCY:-2}" > /tmp/celery-worker.log 2>&1 &

echo "[space] scheduling knowledge seed in background"
(
  sleep 10
  python -m backend.app.knowledge.seed --commercial-draft > /tmp/kb-seed.log 2>&1 \
    || echo "[space] knowledge seed exited non-zero (see /tmp/kb-seed.log)"
) &

echo "[space] starting uvicorn on 0.0.0.0:${PORT:-7860} (version=${APP_VERSION:-unknown})"
uvicorn backend.app.main:app --host 0.0.0.0 --port "${PORT:-7860}" --workers "${WEB_WORKERS:-2}" &
WEB_PID=$!
wait "$WEB_PID"
