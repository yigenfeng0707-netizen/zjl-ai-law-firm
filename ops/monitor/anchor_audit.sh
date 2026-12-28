#!/usr/bin/env bash
# 紫荆莲AI律所 — 审计哈希链每日根锚定（V3.0 R2-06）
# 建议 cron：每天 02:10 执行（备份完成之后）；输出到宿主 ./audit_anchors（compose 已挂载）
set -euo pipefail

APP_DIR="${ZJL_APP_DIR:-/opt/zjl-law-firm}"
cd "$APP_DIR"

echo ">>> $(date '+%F %T') 生成审计链根锚定"
docker compose -f docker-compose.prod.yml exec -T api python -m backend.app.audit.anchor create
