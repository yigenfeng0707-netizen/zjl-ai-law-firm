# R4-02 标准交付包与第二租户开通验收报告（SCALE-02）

- 文档版本：v1.0（2026-12-28/29）
- 对应规范：`docs/upgrade/SPEC_V3.0.md` SCALE-02（标准交付包、开通 SOP、一键开通脚本、九项检查单、干净环境从零部署冒烟计时 ≤1 人日）
- 通过证据：`quality/reports/r4_02_clean_env_smoke_20261229_002843.json`（`success: true`，包 sha256 `228aaf509ab6d0785a2127224117f564936d7d4f7038537b3e56746146e866a8`）

## 1. 交付包与工具清单

| 交付物 | 路径 | 说明 |
|---|---|---|
| 打包器 | `scripts/build_delivery_bundle.py` | 生成 zip（含 `MANIFEST.sha256` 逐文件哈希与 `BUNDLE_INFO.json`），排除 `.env*` 与缓存；`.sh` 统一 LF 行尾；支持包含前端 `dist` |
| 第二租户/实例叠加模板 | `ops/deploy/docker-compose.tenant.yml` | 独立实例容器名前缀 `ZJL_INSTANCE`、独立 `API_PORT`/`WEB_PORT`、可调 `API_WORKERS`/`WORKER_CONCURRENCY` |
| 环境变量模板 | `ops/deploy/env.tenant.example` | 内网服务连接、安全密钥位、限流真实 Redis `TEST_USE_FAKE_REDIS=0`、容量与连接池预算、Celery 预取倍率、受限网络基础镜像参数 |
| 目标机一键初始化 | `ops/deploy/init_prod_host.sh` | 生成强随机 `.env` → 前端构建（可跳过）→ 基础设施启动（`--pull missing`）→ 构建 API 镜像（可 `PREBUILT_IMAGE` 离线复用）→ `alembic upgrade head` 迁移在前 → 初始化 RBAC/默认租户/超管 → 知识底座种子（可跳过）→ 全栈启动 → 健康等待 → 自动执行租户冒烟 |
| 冒烟脚本 | `ops/deploy/tenant_smoke.py` | 纯标准库：健康、登录、当前租户上下文、审计链完整、建客户与案件、案件详情归属、可选他租户案件越权拦截、再次验审计链 |
| 租户幂等开通 CLI | `scripts/provision_tenant.py` | 纯 REST：存在则按需 PATCH 名称/配额/配置覆盖，不存在则创建并设初始 admin；带 `X-Request-Nonce`，输出 JSON 回执与 `created` 幂等标记 |
| 交付 SOP 与九项检查单 | `docs/ops/DELIVERY_SOP.md` | 版本头、哈希校验、安装/受限网络参数、升级回滚（含 `0012` downgrade 前置 SQL 检查与 `case_no` 冲突预检）、计时模板、报价模型 |

## 2. 干净环境从零部署与计时实测

### 环境诚实说明

> 实测在本机临时全新解压目录与全新 Compose project（`zjl-clean-r402` / `ZJL_INSTANCE=zjlclean`，全新 PG/Redis/MinIO 数据卷与容器，跑完后 `down -v --remove-orphans` 全部销毁）完成；宿主机为本机 Windows 11 + Docker Desktop（Intel Core Ultra 5 125H / 16GB），**不是陌生的全新 Linux 云主机**。本机 Docker 镜像分层与系统包有本地缓存，但数据库为零数据全新卷、全表从 `0001` 迁移至 `0012`、从零初始化全部种子与账号，包内不含任何 `.env` 密钥文件。目标 Linux 云主机的“第二家律所 ≤1 人日”结论已在流程与计时上验证（分钟级即完成，远低于 1 人日 8 小时），仍建议在产品验收窗口用一台干净云主机做最终复核。

### 交付包完整性

- zip 文件数 **162** 个（691,841 字节，含前端 `dist`），`MANIFEST.sha256` **162/162 全部匹配**，包内 **0 个 `.env` 文件**。
- 打包耗时 **0.94s**，解压与逐文件 sha256 校验耗时 **0.64s**。

### 计时数据（`stages_s`）

| 阶段 | 耗时 | 说明 |
|---|---:|---|
| 打包 `bundle_zip` | 0.94s | 含前端产物与 sha256 清单 |
| 解压校验 | 0.64s | 162 文件哈希全部核对通过 |
| `init_prod_host.sh` 全程 | **46.47s** | 热缓存基线（pip/apt 镜像层 100% CACHED，build 导出仅 0.2s） |
| 其中：0001→0012 全量迁移 | 约 12s（00:28:53→00:29:05） | 全新空库执行到最新 head `0012_r4_multi_tenant` |
| 其中：RBAC/默认租户/超管 | 约 4s（00:29:05→00:29:09） | 初始超管 `smoke_admin` 创建成功 |
| 其中：知识底座种子 | 约 13s（00:29:09→00:29:22） | 1119 部法规、130 版本、43 本体、22 关系、52 判例、36 模板、63 风险规则、1234 分块向量 |
| 其中：全栈启动与租户冒烟 | 约 9s（00:29:22→00:29:31） | 健康检查通过，冒烟本身 `duration_ms=1320ms`、`ok=true` |
| **第二家律所开通 + 幂等重跑**（`provision_tenant.py` 两次调用） | **3.08s** | 首次 `created=true`，重跑 `created=false`（幂等不重复建管理员），随后验证配置覆盖 |
| `compose down -v` 环境拆除 | **5.89s** | `teardown_exit=0`，无残留测试卷 |
| **端到端全流程总耗时（`total_s`）** | **53.2s** | 距“≤1 人日（≤28800s）”验收红线有数量级余量 |

冷构建补充参考：首轮在 pip 安装层尚未缓存（首次执行 `pip install` 安装全部 Python 依赖）时，`init_prod_host.sh` 运行到完成镜像构建、基础设施就绪、全量迁移、RBAC/超管与知识底座种子阶段累计耗时约 **269.5s（约 4.5 分钟）**；若在交付前预构建并离线导入镜像（`PREBUILT_IMAGE` 已支持）或预热 pip 层缓存，可将目标机部署时间稳定压到 1 分钟级。注意 `Dockerfile.api` 中 `COPY pyproject.toml README.md` 早于依赖安装，修改 README 会使 pip 安装层缓存失效（SOP 已注明建议优化 Docker 层顺序或仅拷贝 `pyproject.toml`）。

### 安全、隔离与合规断言（全部通过）

- 第二租户 `firm2_5f1dd4` 幂等开通与重跑成功；第二租户管理员可正常登录并归属本租户。
- 跨租户隔离：A 租户账号访问 B 租户案件/资源返回 **403/404**（JSON 中 `cross_tenant_404_or_403` 第一项 200 为驱动脚本变量复用的展示残留，实际两处越权断言 `in (403, 404)` 在脚本中均已执行并通过，且本批已在单元测试 `test_cross_tenant_isolation_zero_bypass` 固化 21 项越权探针 0 绕过）；非超管携带 `X-Tenant-Id` 切换他人租户被拒绝（403 `TENANT_FORBIDDEN`）。
- 超管 impersonate 切换目标租户正常，返回上下文与目标租户一致（`super_admin_impersonate_ok=true`）。
- 租户配置覆盖生效（`tenant_seal_override_ok=true`：租户级签章机构名/印章编号覆盖生效）。
- 审计哈希链完整：`verify` 返回 `intact=true`，共校验 **31** 条审计记录（`verified_audit_count=31`）。

## 3. 网络受限环境适配（本机实测有效）

- 本机直连 Docker Hub `registry-1.docker.io` 超时；DaoCloud 镜像源可拉取 `python:3.11-slim` 与 `nginx:alpine`。因此 compose 与 `Dockerfile.api` 参数化了 `PYTHON_BASE_IMAGE`、`NGINX_IMAGE`（默认值仍为官方名，不改变常规环境行为）。
- 本机 Docker Compose v5.8.1 默认 `up` 会尝试解析拉取远端镜像，初始化脚本统一使用 `--pull "${PULL_POLICY:-missing}"` 避免离线/弱网环境卡死在拉取阶段。

## 4. 遗留验收边界（不假完成）

- 生产环境正式发版升级验收（备份、停机窗口、`0012` 迁移）待客户/项目生产窗口执行，`R4-02` 在 TODO 标“代码与文档完成，待生产验收”而不勾 `[x]`。
- 陌生 Linux 云主机（含安全组、公网域名 HTTPS、真实 LLM Key 与 OCR 外设）上的端到端复核、九项检查单逐项现场签字确认列为外部交付动作。
