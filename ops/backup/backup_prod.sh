#!/usr/bin/env bash
# 紫荆莲AI律所 — 生产数据库备份（SPEC SRE-01）
# 运行位置：生产主机（cron 每日 02:00），依赖 docker 容器 zjl-postgres 已运行
# 备份内容：zjl_law（业务库）+ zjl_audit（审计库，独立文件）
# 校验：gzip 完整性 + 文件非空 + SHA256 清单
# 保留：本地 7 天；若配置 ZJL_BACKUP_REMOTE（rclone 远端，如 oss:zjl-backup）则异地保留 90 天
set -euo pipefail

APP_DIR="${ZJL_APP_DIR:-/opt/zjl-law-firm}"
BACKUP_DIR="${ZJL_BACKUP_DIR:-$APP_DIR/backups}"
TS="$(date +%Y%m%d_%H%M%S)"
KEEP_DAYS="${ZJL_BACKUP_KEEP_DAYS:-7}"
PG_CONTAINER="${ZJL_PG_CONTAINER:-zjl-postgres}"

if [ -f "$APP_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$APP_DIR/.env"
  set +a
fi

mkdir -p "$BACKUP_DIR"
cd "$BACKUP_DIR"

BACKED_FILES=()
for db in zjl_law zjl_audit; do
  TCOUNT="$(docker exec -e "PGPASSWORD=${POSTGRES_PASSWORD}" "$PG_CONTAINER" \
    psql -U "${POSTGRES_USER:-zjl_admin}" -d "$db" -tAc "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';" 2>/dev/null | tr -d '[:space:]' || echo 0)"
  if [ "${TCOUNT:-0}" = "0" ]; then
    echo ">>> $db 为空库（0 张表），跳过"
    continue
  fi
  file="${db}_${TS}.sql.gz"
  echo ">>> 备份 $db -> $BACKUP_DIR/$file"
  docker exec -e "PGPASSWORD=${POSTGRES_PASSWORD}" "$PG_CONTAINER" \
    pg_dump -U "${POSTGRES_USER:-zjl_admin}" --format=plain --no-owner --clean --if-exists "$db" \
    | gzip -9 > "$file"
  # 校验：gzip 完整 + 内容非空
  gzip -t "$file"
  if [ "$(stat -c%s "$file")" -lt 1024 ]; then
    echo "ERROR: 备份文件过小，疑似失败: $file" >&2
    exit 1
  fi
  BACKED_FILES+=("$file")
done

if [ "${#BACKED_FILES[@]}" -eq 0 ]; then
  echo "ERROR: 没有任何数据库被备份" >&2
  exit 1
fi
sha256sum "${BACKED_FILES[@]}" > "SHA256_${TS}.txt"

# 本地保留 7 天
find "$BACKUP_DIR" -maxdepth 1 -name "*.sql.gz" -mtime +"$KEEP_DAYS" -delete 2>/dev/null || true
find "$BACKUP_DIR" -maxdepth 1 -name "SHA256_*.txt" -mtime +"$KEEP_DAYS" -delete 2>/dev/null || true

# 异地留存（可选：需要 rclone 与远端配置；未配置则仅本地）
if [ -n "${ZJL_BACKUP_REMOTE:-}" ]; then
  if command -v rclone >/dev/null 2>&1; then
    echo ">>> 同步到异地: $ZJL_BACKUP_REMOTE"
    rclone copy "$BACKUP_DIR" "$ZJL_BACKUP_REMOTE" --include "*_${TS}.sql.gz" --include "SHA256_${TS}.txt" || true
    rclone delete "$ZJL_BACKUP_REMOTE" --min-age 90d --include "*.sql.gz" 2>/dev/null || true
  else
    echo "WARN: 已配置 ZJL_BACKUP_REMOTE 但未安装 rclone，跳过异地同步" >&2
  fi
else
  echo "NOTE: 未配置 ZJL_BACKUP_REMOTE（异地备份待对象存储凭据就绪后启用）"
fi

echo ">>> 备份完成:"
ls -lh "$BACKUP_DIR"/SHA256_"$TS".txt
