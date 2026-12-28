#!/usr/bin/env bash
# 紫荆莲AI律所 — 生产上线后冒烟（V3.0 R1）
# 检查公网健康、前端入口、关键 API 可达与备份目录非空（只读）
# 用法：bash ops/deploy/smoke_prod.sh
set -euo pipefail

HOST="${ZJL_PROD_HOST:-root@47.98.35.86}"
DIR="${ZJL_PROD_DIR:-/opt/zjl-law-firm}"
BASE_URL="${ZJL_BASE_URL:-https://dash.opcopcos.cn}"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)
ssh_prod() { ssh "${SSH_OPTS[@]}" "$HOST" "$@"; }

FAIL=0
check_url() {
  local label="$1" url="$2"
  local code
  code="$(curl -sS -o /dev/null -w '%{http_code}' -m 15 "$url" 2>/dev/null || echo 000)"
  if [ "$code" = "200" ]; then
    echo "  [OK] $label HTTP $code"
  else
    echo "  [FAIL] $label HTTP $code ($url)" >&2
    FAIL=1
  fi
}

echo "== 生产冒烟（只读）=="
check_url "健康检查" "$BASE_URL/api/v1/health"
check_url "前端首页" "$BASE_URL/"
check_url "前端 /legal" "$BASE_URL/legal"

echo "-- 容器状态 --"
ssh_prod "cd '$DIR' && docker compose -f docker-compose.prod.yml ps --format '{{.Name}} {{.Status}}'" || FAIL=1

echo "-- 最近备份文件 --"
ssh_prod "ls -1t '$DIR'/backups/*.sql.gz 2>/dev/null | head -3" || {
  echo "  [FAIL] 未找到备份文件" >&2
  FAIL=1
}

if [ "$FAIL" -ne 0 ]; then
  echo "冒烟未通过 ❌" >&2
  exit 1
fi
echo "冒烟通过 ✅"
