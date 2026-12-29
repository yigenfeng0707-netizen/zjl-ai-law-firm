# R4 升级预检与验收脚本实测自验报告（非客户生产数据）

- 报告日期：2026-12-29
- 目的：为 R4-01 / R4-02“待生产验收”补齐可重复执行的**升级前只读预检**与**升级后只读验收**工具，并在一次性全新 PG16 容器上完成真实验证。
- 诚实边界：自验在临时启动的全新 `pgvector/pgvector:pg16`（宿主机端口 15432）与临时 `redis:7-alpine`（端口 16379）容器上完成，自验结束后两个临时容器均已 `docker rm -f` 销毁。**这不是客户生产环境验收记录**，客户生产窗口仍需按 SOP 实跑并签字归档。

## 1. 交付脚本

| 脚本 | 阶段 | 只读性 | 主要检查项 |
|---|---|---|---|
| `scripts/preflight_prod_upgrade.py` | 升级前（`0011` → `0012` 窗口前） | 纯只读 SELECT/SHOW，不写库不迁移 | 当前 Alembic 版本、PG `max_connections` 与连接池预算（`API_WORKERS×(pool+overflow)+预留 ≤ max_connections`）、`TEST_USE_FAKE_REDIS` 真实 Redis 检查、`case_no` 重号冲突预检、审计全链流式校验与基线链尾锚点输出、关键表行数统计 |
| `scripts/verify_prod_r4.py` | 升级后验收 | 纯只读 SQL/ORM 探针 + 可选 GET 健康检查 | 29 张表 `tenant_id` 存在且 `NOT NULL`（information_schema 直查避免 vector 反射告警）、默认租户 `default` 存在、`alembic_version` 为当前单 head、`uq_cases_tenant_case_no` 约束存在、ORM `TenantScoped` 表集合与迁移 29 表一致、运行期 ORM 租户过滤探针（不存在租户上下文计数=0）、真实 Redis 配置、严格全链审计校验与可选 `after_id` 增量校验、可选 `/api/v1/health` |

## 2. 实测证据

| 场景 | 环境状态 | 实测结果 | 证据文件 |
|---|---|---|---|
| `0011` 正常升级前预检 | 临时 PG16 迁移到 `0011_r3_evidence_portal` | `overall=PASS`，退出码 0（`case_no` 无冲突、池预算 PASS、`real_redis_backend` PASS） | `preflight_r4_0011_pre_upgrade_20261229.json` |
| `0011` 注入重复 `case_no` 后预检 | 在一次性临时容器内模拟历史约束被禁用产生脏重号（2 行同 `ZJL-SELFCHK-DUP`） | **`overall=BLOCK`，退出码 2**，精确识别 `count=2` 重号并输出处置提示；随后清掉测试行 | `preflight_r4_0011_conflict_block_20261229.json` |
| `0012` 升级后验收 | 清掉测试行后 `alembic upgrade head` 至 `0012_r4_multi_tenant` | `overall=PASS`，退出码 0：29/29 `tenant_id NOT NULL`、复合唯一约束存在、ORM 覆盖 29 表一致、非存在租户过滤探针 0 行 | `verify_r4_pg16_selfcheck_20261229.json` |
| PG16 集成测试（真实 Redis） | 同一临时 PG16 + 临时 Redis，`RUN_INTEGRATION=1`、`TEST_USE_FAKE_REDIS=0` | **10/10 passed**（含 8 线程×4 笔共 32 并发会话写审计哈希链无分叉测试） | pytest 实跑输出 |

## 3. 审计链校验改进（本轮配套）

1. **流式分页替代全量加载**：`verify_chain` 由 `.all()` 改为按 `id > cursor` 游标分批读取（默认 `batch_size=1000`），审计表百万行级时内存占用保持 O(batch)；默认返回 `(ok, count, broken)` 语义和 `limit` 参数保持完全向后兼容。
2. **只查哈希相关固定列**：`verify_chain` 改为显式 SELECT 哈希计算所需的 11 列（本来就不含 `tenant_id`）。自验实测发现旧 ORM `select(AuditLog)` 在 `0011` 库会因缺少 `tenant_id` 报 `UndefinedColumn`——修正后预检脚本在升级前库直接可用。
3. **历史存量分叉的诚实处理口径**：若生产 `0011` 库历史存在并发写链分叉（2026-12-29 前代码无 advisory 锁），预检会返回 `audit_chain_baseline=WARN`，**如实报告断点数与前 20 个断点 ID**，并输出链尾 `baseline_anchor`（`last_record_id` / `last_record_hash`）。升级后代码已保证增量不分叉，验收时可同时执行：
   - 严格全链（如实标注历史存量断点）；
   - 基线后增量校验（`python scripts/verify_prod_r4.py --after-id <预检报告baseline_anchor.last_record_id>`，或 `GET /api/v1/audit/verify?after_id=<id>`），返回新增段是否完整。增量参数只用于分段呈现，绝不隐藏全链严格结果。
