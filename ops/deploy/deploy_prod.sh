#!/usr/bin/env bash
# 紫荆莲AI律所 — 生产发布脚本（文件同步式部署，生产目录非 git 仓库）
#
# 用法（Git Bash / Linux / macOS）：
#   bash ops/deploy/deploy_prod.sh
# 可选环境变量：
#   ZJL_PROD_HOST=root@47.98.35.86   ZJL_PROD_DIR=/opt/zjl-law-firm
#
# 流程：同步代码/前端产物 → 重建 api 镜像（worker 共用）→ 重启 api/worker → 重载 web → 健康校验
set -euo pipefail

HOST="${ZJL_PROD_HOST:-root@47.98.35.86}"
DIR="${ZJL_PROD_DIR:-/opt/zjl-law-firm}"
HEALTH_URL="${ZJL_HEALTH_URL:-https://dash.opcopcos.cn/api/v1/health}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)
ssh_prod() { ssh "${SSH_OPTS[@]}" "$HOST" "$@"; }

echo "[1/6] 本地单元测试基线（快速回归）"
if [ "${SKIP_TESTS:-0}" = "1" ]; then
  echo "  - SKIP_TESTS=1，跳过单测"
elif [ -x .venv/Scripts/python.exe ]; then
  .venv/Scripts/python.exe -m pytest tests/unit -q
elif [ -x .venv/bin/python ]; then
  .venv/bin/python -m pytest tests/unit -q
else
  echo "  ! 未找到 .venv，跳过单测"
fi

echo "[2/6] 快照当前生产版本（镜像 tag + 代码/静态产物，保留最近 3 个，用于回滚）"
ssh_prod "set -euo pipefail; cd '$DIR'; mkdir -p releases; TS=\$(date +%Y%m%d_%H%M%S); mkdir -p releases/\$TS
if docker image inspect zjl-api:latest >/dev/null 2>&1; then docker tag zjl-api:latest zjl-api:snap-\$TS; echo zjl-api:snap-\$TS > releases/\$TS/image_tag; fi
tar -czf releases/\$TS/code.tar.gz --exclude='__pycache__' --exclude='*.pyc' backend orchestrator worker frontend/dist ops/deploy/nginx-web.conf docker-compose.prod.yml 2>/dev/null || true
echo \$TS > releases/.latest
ls -1dt releases/2* 2>/dev/null | tail -n +4 | xargs -r rm -rf
echo \"  snapshot: \$TS\""

echo "[3/6] 同步代码到 $HOST:$DIR（不覆盖 .env / 不删线上其他文件）"
tar -czf - --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' \
  backend orchestrator worker alembic \
  frontend/dist ops/deploy/nginx-web.conf ops/backup ops/monitor \
  docker-compose.prod.yml infra/docker/Dockerfile.api infra/postgres/init-multi-db.sh \
  pyproject.toml alembic.ini \
  | ssh_prod "mkdir -p '$DIR' && tar -xzf - -C '$DIR'"

echo "[4/6] 重建镜像并重启 api / worker"
ssh_prod "cd '$DIR' && docker compose -f docker-compose.prod.yml build api && docker compose -f docker-compose.prod.yml up -d api worker"

echo "[5/6] 重载 Nginx（配置有误自动回退，不中断服务）"
ssh_prod "docker exec zjl-web nginx -t >/dev/null 2>&1 && docker exec zjl-web nginx -s reload && echo '  nginx reloaded' || echo '  ! nginx 配置校验失败，已跳过 reload'"

echo "[6/6] 等待容器健康并校验公网"
ssh_prod "cd '$DIR' && for i in \$(seq 1 24); do
  a=\$(docker inspect -f '{{.State.Health.Status}}' zjl-api 2>/dev/null || echo none)
  w=\$(docker inspect -f '{{.State.Health.Status}}' zjl-worker 2>/dev/null || echo none)
  [ \"\$a\" = healthy ] && [ \"\$w\" = healthy ] && break
  sleep 5
done
docker compose -f docker-compose.prod.yml ps --format '{{.Name}} {{.Status}}'
a=\$(docker inspect -f '{{.State.Health.Status}}' zjl-api 2>/dev/null || echo none)
w=\$(docker inspect -f '{{.State.Health.Status}}' zjl-worker 2>/dev/null || echo none)
[ \"\$a\" = healthy ] && [ \"\$w\" = healthy ] || { echo 'ERROR: 容器未达 healthy'; exit 1; }"

curl -fsS -m 15 "$HEALTH_URL"; echo
echo "发布完成：$(git rev-parse --short HEAD 2>/dev/null || echo 'unknown')"
