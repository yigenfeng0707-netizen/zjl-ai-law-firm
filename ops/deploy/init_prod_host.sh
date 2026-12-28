#!/usr/bin/env bash
# 紫荆莲AI律所 — 标准交付包：目标主机本地从零初始化（R4-02 / SCALE-02）
# 适用场景：全新云主机（已安装 Docker Engine + Compose v2）在解压/克隆代码根目录执行。
# 与 ops/deploy/deploy_prod.sh（面向已上线 ECS 的 SSH 滚动更新）区分：本脚本在目标主机本地从零部署。
#
# 可选环境变量：
#   SKIP_FRONTEND_BUILD=1    跳过前端 npm 构建（使用已有 frontend/dist）
#   SKIP_KB_SEED=1           跳过知识底座种子（默认执行 seed）
#   ZJL_INSTANCE=zjl         实例前缀（多实例并存时改）
#   API_PORT=8799 / WEB_PORT=8300
#   ADMIN_USERNAME / ADMIN_PASSWORD  初始平台超管（密码未传则自动生成强随机并仅打印一次）
#   TENANT_NAME              首个默认租户名称（默认 默认律所）
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$APP_DIR"
ENV_FILE="$APP_DIR/.env"
COMPOSE_FILES=(-f docker-compose.prod.yml -f ops/deploy/docker-compose.tenant.yml)

log() { echo ">>> $(date +%H:%M:%S) $*"; }
command -v docker >/dev/null || { echo "错误：未安装 Docker"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "错误：未安装 Docker Compose v2"; exit 1; }

export ZJL_INSTANCE="${ZJL_INSTANCE:-zjl}"
export API_PORT="${API_PORT:-8799}"
export WEB_PORT="${WEB_PORT:-8300}"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-zjl-law-prod}"

# 1. 生成生产级 .env（幂等：已存在不覆盖，保护线上密钥）
if [[ ! -f "$ENV_FILE" ]]; then
  log "生成 .env（强随机 SECRET_KEY / POSTGRES_PASSWORD / REDIS_PASSWORD / FIELD_ENC_KEY）"
PYBIN="$(command -v python3 || command -v python || true)"
  if ! "$PYBIN" -c "import sys" >/dev/null 2>&1; then PYBIN="$(command -v python || true)"; fi
  SECRET_KEY="$(openssl rand -hex 32)"
  PG_PWD="$(openssl rand -hex 18)"
  REDIS_PWD="$(openssl rand -hex 18)"
  FIELD_ENC="$("$PYBIN" -c 'from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())' 2>/dev/null || openssl rand -base64 32 | tr -d '\n' | tr '/+' '_-')"
  ADMIN_PASSWORD_ENV="${ADMIN_PASSWORD:-$(openssl rand -base64 18 | tr -d '/+=' )Aa9}"
  sed \
    -e "s|^SECRET_KEY=.*|SECRET_KEY=${SECRET_KEY}|" \
    -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=${PG_PWD}|" \
    -e "s|^DATABASE_URL=.*|DATABASE_URL=postgresql+psycopg://zjl_admin:${PG_PWD}@postgres:5432/zjl_law|" \
    -e "s|^REDIS_PASSWORD=.*|REDIS_PASSWORD=${REDIS_PWD}|" \
    -e "s|^MINIO_ACCESS_KEY=.*|MINIO_ACCESS_KEY=${MINIO_ACCESS_KEY:-zjlminio}|" \
    -e "s|^MINIO_SECRET_KEY=.*|MINIO_SECRET_KEY=$(openssl rand -hex 18)|" \
    -e "s|^FIELD_ENC_KEY=.*|FIELD_ENC_KEY=${FIELD_ENC}|" \
    -e "s|^PUBLIC_BASE_URL=.*|PUBLIC_BASE_URL=http://localhost:${API_PORT}|" \
    ops/deploy/env.tenant.example > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
else
  log ".env 已存在，沿用现有密钥配置"
  ADMIN_PASSWORD_ENV="${ADMIN_PASSWORD:-}"
fi

# 2. 前端静态产物
if [[ "${SKIP_FRONTEND_BUILD:-0}" != "1" ]]; then
  if [[ ! -f frontend/dist/index.html ]]; then
    log "构建前端 dist"
    (cd frontend && npm ci && npm run build)
  fi
fi

# 3. 拉起基础设施并等待健康
log "启动 postgres / redis / minio"
docker compose "${COMPOSE_FILES[@]}" up -d --pull "${PULL_POLICY:-missing}" postgres redis minio

# 4. 构建 API 镜像（可用 PREBUILT_IMAGE=zjl-api:tag 跳过）
if [[ -n "${PREBUILT_IMAGE:-}" ]]; then
  docker tag "$PREBUILT_IMAGE" zjl-api:latest
else
  log "构建 zjl-api:latest 镜像"
  docker compose "${COMPOSE_FILES[@]}" build api
fi

# 5. 数据库迁移 + RBAC + 默认租户 + 初始超管 + 知识种子（在临时 api 容器内执行）
log "执行 alembic upgrade head"
docker compose "${COMPOSE_FILES[@]}" run --rm -T -e PYTHONPATH=/app api python -m alembic upgrade head
log "初始化 RBAC / 默认租户 / 初始超管"
docker compose "${COMPOSE_FILES[@]}" run --rm -T -e PYTHONPATH=/app -e PYTHONIOENCODING=utf-8 \
  -e "BOOTSTRAP_ADMIN_USERNAME=${ADMIN_USERNAME:-admin_zjl}" \
  -e "BOOTSTRAP_ADMIN_PASSWORD=${ADMIN_PASSWORD_ENV}" \
  -e "DEFAULT_TENANT_NAME=${TENANT_NAME:-默认律所}" \
  api python - <<'PY'
import os
from sqlalchemy import select
from backend.app.db.session import get_session_sync
from backend.app.crypto.service import encrypt_field
from backend.app.models import Role, Tenant, User, UserRole
from backend.app.rbac.service import seed_rbac
from backend.app.security.login_service import hash_password
from backend.app.tenant.context import tenant_context
from backend.app.tenant.service import ensure_default_tenant

db = get_session_sync()
try:
    seed_rbac(db)
    t = ensure_default_tenant(db)
    t.name = os.environ.get("DEFAULT_TENANT_NAME") or t.name
    db.commit()
    uname = os.environ["BOOTSTRAP_ADMIN_USERNAME"]
    pwd = os.environ["BOOTSTRAP_ADMIN_PASSWORD"]
    if not pwd:
        raise SystemExit("BOOTSTRAP_ADMIN_PASSWORD 为空")
    u = db.execute(select(User).where(User.username == uname)).scalar_one_or_none()
    if u is None:
        with tenant_context("default"):
            u = User(username=uname, email=f"{uname}@zjl.local", password_hash=hash_password(pwd),
                     real_name_encrypted=encrypt_field(uname), is_active=True, tenant_id="default")
            db.add(u)
            db.flush()
            role = db.execute(select(Role).where(Role.code == "super_admin")).scalar_one()
            db.add(UserRole(user_id=u.id, role_id=role.id))
            db.commit()
        print(f"已创建初始超管: {uname}")
    else:
        print(f"超管已存在（不重置密码）: {uname}")
finally:
    db.close()
PY
if [[ "${SKIP_KB_SEED:-0}" != "1" ]]; then
  log "灌入法律知识底座种子"
  docker compose "${COMPOSE_FILES[@]}" run --rm -T -e PYTHONPATH=/app api python -m backend.app.knowledge.seed
fi

# 6. 启动应用服务与前端
log "启动 api / worker / beat / web"
docker compose "${COMPOSE_FILES[@]}" up -d --pull "${PULL_POLICY:-missing}" api worker beat web

# 7. 等待健康并执行租户级冒烟
log "等待 API 健康检查通过"
for i in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:${API_PORT}/api/v1/health" >/dev/null 2>&1; then
    break
  fi
  sleep 3
  [[ "$i" == "60" ]] && { echo "API 健康检查超时"; docker compose "${COMPOSE_FILES[@]}" logs --tail=100 api; exit 1; }
done

if [[ -n "${ADMIN_PASSWORD_ENV}" ]]; then
  log "执行租户级冒烟测试"
  "$PYBIN" ops/deploy/tenant_smoke.py \
    --base-url "http://127.0.0.1:${API_PORT}" \
    --username "${ADMIN_USERNAME:-admin_zjl}" \
    --password "${ADMIN_PASSWORD_ENV}"
fi

log "初始化完成。Web 入口：http://<主机IP>:${WEB_PORT}  API：http://<主机IP>:${API_PORT}/api/v1/health"
if [[ "${ADMIN_PASSWORD:-}" == "" && -n "${ADMIN_PASSWORD_ENV}" ]]; then
  log "【仅显示一次】初始超管账号 ${ADMIN_USERNAME:-admin_zjl} 密码：${ADMIN_PASSWORD_ENV}  —— 请立即保存并登录绑定 MFA"
fi
