# 迁移与回滚实测报告：`0012_r4_multi_tenant`（R4-01 SEC-05）

- 实测日期：2026-12-28（UTC+8 本地执行至 2026-12-29 凌晨容器内 UTC 时间）
- 数据库环境：临时 Docker 容器 `pgvector/pgvector:pg16`（PostgreSQL 16 + pgvector），独立端口 5432，空库全新执行 `alembic upgrade head`（0001 → 0012 全部迁移链一次通过）
- 验证脚本：临时脚本 `verify_r4_migration.py`（驱动 `alembic downgrade` / `upgrade` + 原生 SQL 校验），执行完成后已按要求拆除临时验证容器

## 1. 测试步骤与实测结果

1. **干净库升级至 0012**：`alembic upgrade head` 成功（`0012_r4_multi_tenant`），`tenants` 表自动写入 `id='default'`（`name='默认律所（存量迁移）'`, `status='active'`）。
2. **回退至 0011 并构造旧单租户存量数据**：
   - 确认 0011 下 `cases` 无 `tenant_id` 列；
   - 插入存量用户 `usr_stock1`、客户 `cli_stock1`、案件 `case_stock1`（`case_no='ZJL-STOCK-001'`）、审计记录 `STOCK_TEST`（哈希链字段完整）、客户时间线 `tl_stock1`（`prev_hash='GENESIS'`）。
3. **升级至 0012 验证旧单租户无感迁移**：
   - 上述 5 类存量行（含带禁改触发器的 `audit_logs` 与 `client_timeline`）`tenant_id` 全部为 `'default'`，无需执行任何 `UPDATE`（PG11+ `ADD COLUMN ... DEFAULT` 元数据回填，未触发“只追加”触发器报错）；
   - `tenants` 默认租户存在且 `status='active'`；
   - 全库共 **29 张业务表**存在 `tenant_id` 列，且逐表 `information_schema.columns.is_nullable` 全部为 `'NO'`（与 `SHARED_PLATFORM_TABLES` 14 张共享表互补）；
   - `cases` 原全局唯一约束 `uq_cases_case_no` 已移除，新复合唯一约束 `uq_cases_tenant_case_no` 生效，索引 `ix_<table>_tenant_id` 已建立（`llm_usage_records` 原 `0010` 索引幂等复用）。
4. **禁改触发器未被破坏**：
   - `UPDATE audit_logs SET detail='x'` 被原触发器拒绝（错误信息含 `审计日志为只追加数据，禁止修改或删除`）；
   - `UPDATE client_timeline SET event_type='hack'` 被原触发器拒绝（错误信息含 `CRM 时间线为只追加数据，禁止修改`）。
5. **租户内案件编号唯一性**：
   - 在 `tenant_b` 插入 `case_no='ZJL-STOCK-001'`（与 default 存量同号）**成功**（跨租户允许同号）；
   - 在 `tenant_b` 再插入相同 `case_no` **失败**，报 `uq_cases_tenant_case_no` 违反唯一约束（同租户拒绝重号）。
6. **可逆性复验**：清理测试用 `tenant_b` 案件行 → `alembic downgrade 0011_r3_evidence_portal` 成功 → 再次 `alembic upgrade 0012_r4_multi_tenant` 成功。downgrade 中 `llm_usage_records.tenant_id`（0010 原生字段）被正确保留未误删。
7. **CI 同口径集成验证**：在同一 PG16 容器重置 schema 后重跑 `alembic upgrade head` 并执行 `RUN_INTEGRATION=1 pytest tests/integration -m integration`，结果 **9 passed**（与 CI integration-test 环境变量一致）。

## 2. 结论与回滚提醒

- `0012` 满足“旧单租户无感升级、哈希链/时间线触发器零破坏、严格单 head、可升级可回退”。
- 生产 downgrade 回退 `0011` 前，必须先处理非 `default` 租户业务数据及跨租户相同 `case_no`（预检 SQL 已写入 `docs/ops/DELIVERY_SOP.md` §6.2）。
