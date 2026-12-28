#!/usr/bin/env bash
# 紫荆莲AI律所 — 知识库生产上线与核验（V3.0 R1-03/04/06）
#
# 前置：已通过 ops/deploy/deploy_prod.sh 部署含 0005_kb_ops + T-16 的版本；
#       生产 .env 已配置真实 embedding 端点（禁止 Mock 回退）。
# 用法：
#   bash ops/deploy/rollout_kb_prod.sh
# 可选环境变量：
#   COMMERCIAL_DRAFT=1      商业数据源（北大法宝）新条目入草稿区（默认 1，V3.0 LAW-01）
#   REBUILD_EMBEDDINGS=1    强制全量重建向量块（首次上线默认 1）
#   REPORT_DIR=quality/reports
set -euo pipefail

HOST="${ZJL_PROD_HOST:-root@47.98.35.86}"
DIR="${ZJL_PROD_DIR:-/opt/zjl-law-firm}"
HEALTH_URL="${ZJL_HEALTH_URL:-https://dash.opcopcos.cn/api/v1/health}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)
ssh_prod() { ssh "${SSH_OPTS[@]}" "$HOST" "$@"; }

COMMERCIAL_DRAFT="${COMMERCIAL_DRAFT:-1}"
REBUILD_EMBEDDINGS="${REBUILD_EMBEDDINGS:-1}"
REPORT_DIR="${REPORT_DIR:-quality/reports}"
STAMP="$(date +%Y%m%d_%H%M%S)"
REPORT="$REPORT_DIR/kb_rollout_${STAMP}.txt"
mkdir -p "$REPORT_DIR"

echo "[1/6] 部署前备份数据库"
ssh_prod "cd '$DIR' && bash ops/backup/backup_prod.sh"

echo "[2/6] 数据库迁移至 head（幂等）"
ssh_prod "cd '$DIR' && docker compose -f docker-compose.prod.yml run --rm --no-deps api alembic upgrade head"

echo "[3/6] 种子目标统计（dry-run，不写库）"
ssh_prod "cd '$DIR' && docker compose -f docker-compose.prod.yml run --rm --no-deps api python -m backend.app.knowledge.seed --dry-run"

SEED_ARGS=""
if [ "$COMMERCIAL_DRAFT" = "1" ]; then
  SEED_ARGS="$SEED_ARGS --commercial-draft"
fi
if [ "$REBUILD_EMBEDDINGS" = "1" ]; then
  SEED_ARGS="$SEED_ARGS --rebuild-embeddings"
fi

echo "[4/6] 执行种子导入与向量重建（参数:${SEED_ARGS:- 默认}）"
ssh_prod "cd '$DIR' && docker compose -f docker-compose.prod.yml run --rm --no-deps api python -m backend.app.knowledge.seed ${SEED_ARGS}"

echo "[5/6] 核验：规模/发布态守卫/引用抽样（输出同时归档 $REPORT）"
ssh_prod "cd '$DIR' && docker compose -f docker-compose.prod.yml run --rm --no-deps api python -m backend.app.knowledge.verify_rollout --sample 20" | tee "$REPORT"

echo "[6/6] 公网健康校验"
curl -fsS -m 15 "$HEALTH_URL"; echo
echo "知识库上线完成，核验报告：$REPORT"
