#!/bin/bash
# 数据库恢复演练脚本（SPEC 1.7：月度恢复演练）
# 用法: bash infra/postgres/restore.sh <备份文件.sql.gz> [数据库名]
set -e

FILE="$1"
DB_NAME="${2:-zjl_law}"
DB_HOST="${POSTGRES_HOST:-localhost}"
DB_PORT="${POSTGRES_PORT:-5432}"
DB_USER="${POSTGRES_USER:-zjl_admin}"

if [ -z "$FILE" ] || [ ! -f "$FILE" ]; then
  echo "用法: bash restore.sh <备份文件.sql.gz> [数据库名]"
  echo "示例: bash restore.sh backups/zjl_law_20260101_000000.sql.gz zjl_law"
  exit 1
fi

echo ">>> 警告: 将把 [$FILE] 恢复到数据库 [$DB_NAME]，现有数据会被清理"
read -p ">>> 确认继续? (yes/no): " confirm
[ "$confirm" = "yes" ] || { echo "已取消"; exit 0; }

echo ">>> 恢复中..."
if [[ "$FILE" == *.gz ]]; then
  gunzip -c "$FILE" | PGPASSWORD="${POSTGRES_PASSWORD}" psql \
    -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1
else
  PGPASSWORD="${POSTGRES_PASSWORD}" psql \
    -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 < "$FILE"
fi

echo ">>> 恢复完成，建议执行完整性校验:"
echo "    alembic check && pytest tests/integration -m integration"
