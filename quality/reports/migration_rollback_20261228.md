# 迁移与旧代码回滚兼容演练报告（2026-12-28）

## 范围与方法

- 环境：本机一次性 Docker 容器 `pgvector/pgvector:pg16`（随机 127.0.0.1 端口），演练完成后容器已 `docker rm -f` 销毁；未连接、未修改任何生产数据库。
- 旧代码基线：`git archive origin/master`（`5877793`，部署知识运营前端前的已推送版本）导出到独立临时目录，复用本地虚拟环境运行旧 ORM 与旧 Alembic CLI。
- 数据库起点：Alembic `0005_kb_ops`，预置基线 `users` 与 `payment_orders` 数据。

## 验证结果

| 验证项 | 结果 | 说明 |
|---|---|---|
| `alembic upgrade`：`0005_kb_ops → head`（含 0006–0009） | PASS | `users.mfa_enabled`、`payment_orders.refund_no`、`digital_staff_messages.request_id` 与 `digital_staff_handoffs` 均按预期存在 |
| 升级后新库上运行 `origin/master` 旧代码 ORM | PASS | 旧模型确认无 `mfa_enabled/refund_no` 字段；可查询升级前用户、插入新订单并提交；新列默认值正确（旧插入订单 `refund_no IS NULL`，原用户 `mfa_enabled=false`） |
| `alembic downgrade`：`head → 0005_kb_ops` | PASS | 0006–0009 新增列与表全部移除 |
| 再次 `alembic upgrade head` | PASS | 重新升级成功，预置基线用户数据未丢失 |
| 回滚代码后执行**旧代码自带的** `alembic current` | **FAIL（预期行为）** | 报错 `Can't locate revision identified by '0009_digital_staff_hardening'`：数据库停留在新版本号，而旧镜像 Alembic 目录只认识旧 revision |

## 额外发现：`alembic check` 存在历史 autogenerate 漂移

在全新 PG16 按迁移链升级到当前 head 后运行 `alembic check` 返回非 0。差异主要为历史迁移与 ORM 定义之间的命名/类型细节，包括：

- 早期索引命名不一致（例如模型 `index=True` 默认名 `ix_digital_staff_sessions_role_code` 与迁移手写 `ix_dss_role_code`）；
- `timestamptz` 类型表示与 autogenerate 对比、既有索引增删差异。

因此本次**不将 `alembic check` 作为 R1 发布门禁**；结构正确性以“干净 PG 从 0005 升级、降级、再升级 + 目标列/表断言 + 旧镜像读写兼容”验证为准。历史索引命名收敛另立迁移任务，不在发布窗口临时改旧迁移。

## 对运维脚本和手册的处置

1. `deploy_prod.sh` 快照归档补齐 `alembic/`、`alembic.ini`、`pyproject.toml`，去掉 `tar ... || true`，并验证归档可读；首次部署无旧镜像时仍写入空 `image_tag`。
2. `rollback_prod.sh` 重构为：
   - 先校验旧镜像 tag、快照归档完整性；
   - 先切回旧镜像 api/worker 并确认 HTTP 健康（失败则不改动宿主机代码树）；
   - 再清理宿主受管代码目录并从快照恢复（消除“新目录残留”），恢复 nginx 配置并验证 API/Web；
   - 全程不执行自动数据库 downgrade；成功后消费本次快照，保留更早快照用于连续回滚。
3. 回滚后的数据库版本查询统一通过 PostgreSQL 容器内 `psql ... SELECT version_num FROM alembic_version` 完成，**禁止在回滚后的旧容器里运行 `alembic current/upgrade`**。
4. 已用 mock `docker` / `curl` 在临时目录实际执行 `rollback_prod.sh` 远端 shell 主体：新版本残留文件（`digital_staff_extra.py`、`0009.py`、新前端 hash）全部清除、旧文件恢复、快照仅在健康验证通过后消费、无 `image_tag` 的首次部署快照在触碰 Docker 前拒绝执行——**结果 PASS**。

## 尚需生产/旧 staging 验证

本机验证证明“容器镜像烘焙代码 + ORM 向后兼容”在 0006–0009 上成立。正式上线窗口前仍须在旧机 staging 或克隆库上演练一次真实容器镜像切换（`docker compose up -d` + `rollback_prod.sh`），因为本机演练未拉取生产 `.env`、域名、Redis 队列和对象存储状态。
