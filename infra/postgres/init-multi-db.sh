#!/bin/bash
# PostgreSQL 多库初始化：主库 zjl_law + 独立审计库 zjl_audit（SPEC 1.5 审计隔离）
set -e
set -u

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<-EOSQL
    CREATE DATABASE zjl_audit;
    GRANT ALL PRIVILEGES ON DATABASE zjl_audit TO $POSTGRES_USER;
EOSQL

# 在两个库中均启用 pgvector 扩展（SPEC 1.3.4 RAG 向量检索）
for db in zjl_law zjl_audit; do
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$db" <<-EOSQL
      CREATE EXTENSION IF NOT EXISTS vector;
      CREATE EXTENSION IF NOT EXISTS "pgcrypto";
EOSQL
done

echo ">>> PostgreSQL 多库初始化完成: zjl_law + zjl_audit, pgvector 已启用"
