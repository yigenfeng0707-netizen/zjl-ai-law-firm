#!/bin/bash
# 数据库备份脚本（SPEC 1.7：数据库日备 + 异地备份）
# 用法: bash infra/postgres/backup.sh [备份目录]
set -e

BACKUP_DIR="${1:-./backups}"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
DB_HOST="${POSTGRES_HOST:-localhost}"
DB_PORT="${POSTGRES_PORT:-5432}"
DB_USER="${POSTGRES_USER:-zjl_admin}"

mkdir -p "$BACKUP_DIR"

# 备份业务库与审计库（审计库独立，防篡改证据完整）
for db in zjl_law zjl_audit; do
  FILE="$BACKUP_DIR/${db}_${TIMESTAMP}.sql.gz"
  echo ">>> 备份 $db -> $FILE"
  PGPASSWORD="${POSTGRES_PASSWORD}" pg_dump \
    -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
    --format=plain --no-owner --clean --if-exists \
    "$db" | gzip -9 > "$FILE"
done

# 清理过期备份（保留 30 天；律所档案法规要求另走归档流程）
find "$BACKUP_DIR" -name "*.sql.gz" -mtime +30 -delete 2>/dev/null || true

echo ">>> 备份完成"
ls -lh "$BACKUP_DIR"/*_"$TIMESTAMP".sql.gz
