#!/usr/bin/env bash
# 紫荆莲AI律所 — 生产发布脚本（文件同步式部署，生产目录非 git 仓库）
#
# 用法（Git Bash / Linux / macOS）：
#   bash ops/deploy/deploy_prod.sh
# 可选环境变量：
#   ZJL_PROD_HOST=root@47.98.35.86   ZJL_PROD_DIR=/opt/zjl-law-firm
#   BUILD_FRONTEND=1   发布前执行前端构建（cd frontend && npm run build）
#   CONFIRM_TARGET_ENV=prod|staging   必填：显式确认目标环境（默认生产 host 必须为 prod，staging 须 ZJL_TARGET_ENV=staging）
#   EMERGENCY_CHANGE_ID=<工单号>      设置后才允许 SKIP_TESTS=1 / SKIP_BACKUP=1（非紧急禁止跳过并打印告警）
#   SKIP_MIGRATE=1     跳过 alembic 升级（仅紧急回退用）
#   SKIP_PREFLIGHT=1   跳过本地预检（不推荐）
#
# 流程：预检/单测 → 快照 → 同步代码/前端产物 → 重建镜像 → 备份 DB → 迁移 →
#       重启 api/worker → 重载 nginx → 健康校验 → 记录发布元数据
set -euo pipefail

HOST="${ZJL_PROD_HOST:-root@47.98.35.86}"
DIR="${ZJL_PROD_DIR:-/opt/zjl-law-firm}"
HEALTH_URL="${ZJL_HEALTH_URL:-https://dash.opcopcos.cn/api/v1/health}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

# ---- 发布目标环境显式确认（防本机误执行默认参数打到生产）----
DEFAULT_PROD_HOST="root@47.98.35.86"
TARGET_ENV="${ZJL_TARGET_ENV:-}"
if [ -z "$TARGET_ENV" ]; then
  if [ "$HOST" = "$DEFAULT_PROD_HOST" ]; then TARGET_ENV="prod"; else TARGET_ENV="staging"; fi
fi
if [ "$TARGET_ENV" != "prod" ] && [ "$TARGET_ENV" != "staging" ]; then
  echo "ERROR: ZJL_TARGET_ENV 仅允许 prod 或 staging（当前: '$TARGET_ENV'）" >&2
  exit 1
fi
if [ "$HOST" = "$DEFAULT_PROD_HOST" ] && [ "$TARGET_ENV" != "prod" ]; then
  echo "ERROR: 默认生产主机 $DEFAULT_PROD_HOST 不允许声明为 staging 目标" >&2
  exit 1
fi
if [ "${CONFIRM_TARGET_ENV:-}" != "$TARGET_ENV" ]; then
  echo "ERROR: 发布目标环境确认失败：目标 HOST=$HOST 对应环境=$TARGET_ENV，须显式设置 CONFIRM_TARGET_ENV=$TARGET_ENV 后重试" >&2
  exit 1
fi
echo "== 目标环境已确认: $TARGET_ENV ($HOST:$DIR) =="

# ---- 非紧急禁止跳过单测/备份；紧急必须附变更工单号并醒目告警 ----
if [ "${SKIP_TESTS:-0}" = "1" ] || [ "${SKIP_BACKUP:-0}" = "1" ]; then
  if [ -z "${EMERGENCY_CHANGE_ID:-}" ]; then
    echo "ERROR: 非紧急变更禁止 SKIP_TESTS=1 或 SKIP_BACKUP=1；如属紧急发布须显式设置 EMERGENCY_CHANGE_ID=<变更工单号>" >&2
    exit 1
  fi
  echo "!!! 紧急变更模式 EMERGENCY_CHANGE_ID=${EMERGENCY_CHANGE_ID}：将跳过项 SKIP_TESTS=${SKIP_TESTS:-0} SKIP_BACKUP=${SKIP_BACKUP:-0}（须事后补测/补备份） !!!"
fi

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)
ssh_prod() { ssh "${SSH_OPTS[@]}" "$HOST" "$@"; }

GIT_SHA="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
DIRTY="$(git status --porcelain 2>/dev/null | wc -l | tr -d ' ')"
RELEASED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "== 发布基线: $GIT_SHA（未提交文件: $DIRTY）=="

if [ "${BUILD_FRONTEND:-0}" = "1" ]; then
  echo "[0/8] 构建前端产物"
  (cd frontend && npm run build)
fi

echo "[1/8] 本地预检与单元测试基线"
if [ "${SKIP_PREFLIGHT:-0}" != "1" ]; then
  bash ops/deploy/preflight.sh
fi
if [ "${SKIP_TESTS:-0}" = "1" ]; then
  echo "  - SKIP_TESTS=1，跳过单测"
elif [ -x .venv/Scripts/python.exe ]; then
  .venv/Scripts/python.exe -m pytest tests/unit -q
elif [ -x .venv/bin/python ]; then
  .venv/bin/python -m pytest tests/unit -q
else
  echo "  ! 未找到 .venv，跳过单测"
fi

echo "[2/8] 快照当前生产版本（镜像 tag + 代码/静态产物，保留最近 3 个，用于回滚）"
ssh_prod "set -euo pipefail; cd '$DIR'; mkdir -p releases; TS=\$(date +%Y%m%d_%H%M%S); mkdir -p releases/\$TS
: > releases/\$TS/image_tag
if docker image inspect zjl-api:latest >/dev/null 2>&1; then docker tag zjl-api:latest zjl-api:snap-\$TS; echo zjl-api:snap-\$TS > releases/\$TS/image_tag; fi
tar -czf releases/\$TS/code.tar.gz --exclude='__pycache__' --exclude='*.pyc' backend orchestrator worker alembic frontend/dist ops docker-compose.prod.yml infra/docker/Dockerfile.api infra/postgres/init-multi-db.sh pyproject.toml alembic.ini
tar -tzf releases/\$TS/code.tar.gz >/dev/null
if [ -f releases/.current_sha ]; then cp releases/.current_sha releases/\$TS/previous_sha; fi
echo \$TS > releases/.latest
ls -1dt releases/2* 2>/dev/null | tail -n +4 | xargs -r rm -rf
echo \"  snapshot: \$TS\""

echo "[3/8] 同步代码到 $HOST:$DIR（不覆盖 .env / 不删线上其他文件）"
tar -czf - --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' \
  backend orchestrator worker alembic \
  frontend/dist ops \
  docker-compose.prod.yml infra/docker/Dockerfile.api infra/postgres/init-multi-db.sh \
  pyproject.toml alembic.ini \
  | ssh_prod "mkdir -p '$DIR' && tar -xzf - -C '$DIR'"

echo "[4/8] 重建镜像（现有容器保持在线，不中断服务）"
ssh_prod "cd '$DIR' && docker compose -f docker-compose.prod.yml build api"

echo "[5/8] 部署前数据库备份"
if [ "${SKIP_BACKUP:-0}" = "1" ]; then
  echo "  ! SKIP_BACKUP=1，跳过部署前备份（高风险）"
else
  ssh_prod "cd '$DIR' && bash ops/backup/backup_prod.sh"
fi

echo "[6/8] 数据库迁移（alembic upgrade head，幂等；失败则旧容器仍在服务，可回滚）"
if [ "${SKIP_MIGRATE:-0}" = "1" ]; then
  echo "  ! SKIP_MIGRATE=1，跳过迁移（仅限紧急回退）"
else
  ssh_prod "cd '$DIR' && docker compose -f docker-compose.prod.yml run --rm --no-deps api alembic upgrade head"
fi

echo "[7/8] 重启 api / worker / beat 并等待健康"
ssh_prod "cd '$DIR' && docker compose -f docker-compose.prod.yml up -d api worker beat
for i in \$(seq 1 24); do
  a=\$(docker inspect -f '{{.State.Health.Status}}' zjl-api 2>/dev/null || echo none)
  w=\$(docker inspect -f '{{.State.Health.Status}}' zjl-worker 2>/dev/null || echo none)
  b=\$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' zjl-beat 2>/dev/null || echo none)
  { [ \"\$b\" = healthy ] || [ \"\$b\" = running ]; } && [ \"\$a\" = healthy ] && [ \"\$w\" = healthy ] && break
  sleep 5
done
docker compose -f docker-compose.prod.yml ps --format '{{.Name}} {{.Status}}'
a=\$(docker inspect -f '{{.State.Health.Status}}' zjl-api 2>/dev/null || echo none)
w=\$(docker inspect -f '{{.State.Health.Status}}' zjl-worker 2>/dev/null || echo none)
b=\$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' zjl-beat 2>/dev/null || echo none)
[ \"\$a\" = healthy ] && [ \"\$w\" = healthy ] && { [ \"\$b\" = healthy ] || [ \"\$b\" = running ]; } || { echo 'ERROR: api/worker/beat 未达健康运行状态'; exit 1; }"

echo "[7.5/8] 重载 Nginx（配置有误自动跳过，不中断服务）"
ssh_prod "docker exec zjl-web nginx -t >/dev/null 2>&1 && docker exec zjl-web nginx -s reload && echo '  nginx reloaded' || echo '  ! nginx 配置校验失败，已跳过 reload'"

echo "[8/8] 公网健康校验 + 记录发布元数据"
curl -fsS -m 15 "$HEALTH_URL"; echo
ssh_prod "cd '$DIR' && echo '$GIT_SHA' > releases/.current_sha && TS=\$(cat releases/.latest) && printf 'git_sha=%s\ndeployed_at=%s\n' '$GIT_SHA' '$RELEASED_AT' > releases/\$TS/release.txt"
echo "发布完成：$GIT_SHA"
