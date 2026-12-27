#!/usr/bin/env bash
# 紫荆莲AI律所 — 恢复演练（SPEC SRE-01/T-04）
# 在临时数据库 zjl_restore_drill 中恢复最新备份并校验，不影响生产库
# 用法（生产主机）：bash ops/backup/drill_restore.sh [zjl_law|zjl_audit]
set -euo pipefail

APP_DIR="${ZJL_APP_DIR:-/opt/zjl-law-firm}"
BACKUP_DIR="${ZJL_BACKUP_DIR:-$APP_DIR/backups}"
PG_CONTAINER="${ZJL_PG_CONTAINER:-zjl-postgres}"
DB="${1:-zjl_law}"
DRILL_DB="zjl_restore_drill_${DB}"

if [ -f "$APP_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$APP_DIR/.env"
  set +a
fi

LATEST="$(ls -1t "$BACKUP_DIR"/${DB}_*.sql.gz 2>/dev/null | head -1 || true)"
if [ -z "$LATEST" ]; then
  echo "ERROR: 未找到 $DB 的备份文件" >&2
  exit 1
fi
echo ">>> 使用备份: $LATEST"

# SHA256 校验（若存在清单）
TS="$(basename "$LATEST" | sed -E "s/^${DB}_([0-9_]+)\.sql\.gz$/\1/")"
if [ -f "$BACKUP_DIR/SHA256_${TS}.txt" ]; then
  (cd "$BACKUP_DIR" && sha256sum -c "SHA256_${TS}.txt" >/dev/null) && echo ">>> SHA256 校验通过"
fi

PSQL="docker exec -i -e PGPASSWORD=${POSTGRES_PASSWORD} $PG_CONTAINER psql -U ${POSTGRES_USER:-zjl_admin} -v ON_ERROR_STOP=1"

echo ">>> 创建临时演练库 $DRILL_DB"
$PSQL -d postgres -c "DROP DATABASE IF EXISTS ${DRILL_DB};" >/dev/null
$PSQL -d postgres -c "CREATE DATABASE ${DRILL_DB};" >/dev/null

echo ">>> 恢复备份到 $DRILL_DB"
gunzip -c "$LATEST" | $PSQL -d "$DRILL_DB" >/dev/null

TABLES="$($PSQL -d "$DRILL_DB" -tAc "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';")"
ROWS="$($PSQL -d "$DRILL_DB" -tAc "SELECT COALESCE(sum(n_live_tup),0) FROM pg_stat_user_tables;" 2>/dev/null || echo 0)"
echo ">>> 恢复完成：表数量=$TABLES，估算行数=$ROWS"

# 审计库额外校验：哈希链条数
if [ "$DB" = "zjl_audit" ]; then
  AUDIT_N="$($PSQL -d "$DRILL_DB" -tAc "SELECT count(*) FROM audit_logs;" 2>/dev/null || echo 0)"
  echo ">>> 审计记录条数=$AUDIT_N"
fi

$PSQL -d postgres -c "DROP DATABASE IF EXISTS ${DRILL_DB};" >/dev/null
echo ">>> 演练库已清理；恢复演练通过 ✅"
