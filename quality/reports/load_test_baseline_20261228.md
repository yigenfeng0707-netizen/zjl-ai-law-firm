# R4-03 容量与性能压测基线报告（SCALE-03）

- 文档版本：v1.0（2026-12-29 基线运行日 `20261229_011818`）
- 对应规范：`docs/upgrade/SPEC_V3.0.md` SCALE-03（50 并发 / 100 案件日基线；P50/P95、瓶颈、扩容阈值入 SOP；队列/限流验证）
- 原始证据 JSON（同目录）：
  - `load_test_r4_baseline_summary_20261229.json`（权威汇总）
  - `load_test_r4_clean_mixed_50_concurrency_60s_20261229_011818.json`
  - `load_test_r4_clean_mixed_100_concurrency_30s_20261229_011818_pg300.json`
  - `load_test_r4_clean_rate_limit_20261229_011818.json`
  - `load_test_r4_clean_celery_queue_20261229_011818.json`
  - `load_test_r4_clean_mixed_100_concurrency_30s_20261229_011315.json`（PG `max_connections=100` 连接耗尽对照证据）

## 1. 压测环境与诚实口径声明

> **重要声明：本报告数据来自本机开发工作站实测，不是 4C8G Linux 云服务器实测结果。** 4C8G / 8C16G 的扩容阈值与容量上限为基于本次瓶颈证据的工程推导阈值，必须在目标 Linux 机型上复测校准（`scripts/load_test_r4.py` 可直接复用）。

| 项目 | 实测配置 |
|---|---|
| CPU | Intel Core Ultra 5 125H（14 物理核 / 18 逻辑线程） |
| 内存 | 15.7 GB（系统报告约 16GB） |
| 操作系统 | Windows 11 + Docker Desktop（WSL2 后端） |
| API 进程 | 本地 `.venv` Python 3.11 启动 `uvicorn --workers 4`（`127.0.0.1:18010`，独立临时端口；与用户既有 8010 端口容器隔离） |
| PostgreSQL | `pgvector/pgvector:pg16` 容器（`zjl-r4-pg`），宿主机端口映射 5432 |
| Redis | `redis:7-alpine` 容器（`zjl-r4-redis`），宿主机映射 6379；**压测显式设置 `TEST_USE_FAKE_REDIS=0`** 走真实 Redis |
| 对象存储 | `bitnamilegacy/minio:2024.9.22` 独立临时容器（端口 19010，独立桶 `zjl-secure`），测试对象压测后全部清理并 `docker rm -f` |
| LLM 与计费 | 未配置任何外部 LLM Key（走内置 Mock，成本 ¥0，**不代表真实 LLM 管道耗时与成本**）；成本预算上限临时放宽为 ¥100,000/日避免 Mock 基线被预算拦截 |
| 限流配置 | `RATE_LIMIT_PER_MINUTE=120`（生产默认 120/分钟/用户） |
| 负载构成（混合场景） | 案件列表 `GET /cases?limit=20` 30%、案件详情 `GET /cases/{id}` 25%、新建案件 `POST /cases` 15%、文档上传 `POST /cases/{id}/documents`（约 1KB 文本，MinIO 加密写入 + pgvector 列）15%、CRM 客户时间线 `GET /crm/clients/{id}/timeline` 15% |
| 数据隔离 | 每场压测创建独立临时租户 `lt_<hex>`、预建 `lawyer` 角色用户（每人 4 个种子案，`CaseMember` 行级归属），压测后清理业务行与 MinIO 对象，PG 审计行按只追加设计保留 |

**本机网络开销实测**：`100` 次 `SELECT 1` 从 Windows 宿主机经映射端口访问 PG 耗时 **302.81ms**（~3.03ms/次往返），而在同一 Docker 网络命名空间内直连仅 **59.87ms**（~0.60ms/次往返），相差 **5 倍**。单请求涉及十余次 SQL/Redis 往返加事务提交，宿主机映射代理 RTT 是本机压测延迟的重要非应用因素；原生 Linux 同机或同内网部署 RTT 通常在亚毫秒以下。

## 2. 50 并发 / 60s 基线结果（PG `max_connections=300`，池 `20+10`/进程）

- 负载窗口：`wall_seconds=66.17s`（含 5s 爬坡与在途请求收尾），总请求 **2690**，全部 **HTTP 200**。
- **5xx/连接异常数 = 0（0.00%）**，限流 429 = 0；案件编号重复数 **0**。
- 压测期间新建案件 **400** 件，写入速率 **6.05 案/秒**；按 24h 不间断折算上限约 52 万件/日（仅反映本机空载无 LLM 下 `create_case` 本身吞吐，**不是业务容量承诺**；对照 SCALE-03 的“100 案件/日”业务量口径，即使按 8 小时工作窗也仅 0.0035 案/秒，业务量本身远低于吞吐瓶颈，容量瓶颈在在线并发交互与后台 LLM 管道）。
- MinIO 测试上传对象 **421** 个全部清理完成，DB 业务行清理完成（`db_cleanup_done=true`）。

| 接口 | 请求数 | P50 (ms) | P95 (ms) | P99 (ms) | 200 | 429 | 5xx/异常 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 整体混合 | 2690 | 1056.52 | 2316.50 | 3304.87 | 2690 | 0 | 0 |
| 新建案件 `case_create` | 400 | 1693.37 | 3405.49 | 4174.52 | 400 | 0 | 0 |
| 案件详情 `case_detail` | 670 | 925.80 | 1780.90 | 2233.66 | 670 | 0 | 0 |
| 案件列表 `case_list` | 818 | 928.18 | 1864.69 | 2343.03 | 818 | 0 | 0 |
| CRM 时间线 `crm_timeline` | 381 | 909.28 | 1777.50 | 2562.08 | 381 | 0 | 0 |
| 文档上传 `doc_upload` | 421 | 1199.83 | 2124.21 | 2489.68 | 421 | 0 | 0 |

## 3. 100 并发 / 30s 压测结果与 PG 连接上限对照

在 `PG max_connections=300`、单进程连接池 `20+10` 条件下：

- 负载窗口 `wall_seconds=36.86s`（含爬坡），总请求 **1560**，全部 **HTTP 200**；**5xx/异常 = 0（0.00%）**，429 = 0；新建案件 **233** 个，编号重复 **0**；MinIO 对象 **241** 个全部清理。
- 整体 P50 **2030.59ms**、P95 **3669.87ms**、P99 **4451.94ms**，吞吐 **42.32 RPS**。

| 接口 | 请求数 | P50 (ms) | P95 (ms) | 状态码 |
|---|---:|---:|---:|---|
| 新建案件 | 233 | 3113.24 | 4409.84 | 200×233 |
| 案件详情 | 384 | 1884.24 | 2849.58 | 200×384 |
| 案件列表 | 493 | 1873.12 | 2782.13 | 200×493 |
| CRM 时间线 | 209 | 1858.76 | 2811.96 | 200×209 |
| 文档上传 | 241 | 2151.85 | 3396.97 | 200×241 |

**PG 默认 `max_connections=100` 对照实验（真实复现的容量悬崖）**：在同样的 4 个 API worker（每进程 `pool_size=20, max_overflow=10`，理论上限合计 `4×30=120` 连接）下，PG 保持默认 `max_connections=100` 时跑 100 并发，数据库报 `FATAL: sorry, too many clients already`，单进程内 `QueuePool` 也伴随 15s 等待超时，100 并发场景出现 **85 个 HTTP 500 + 77 个连接读取异常（错误率 9.87%）**；当连接池改为 `10+8`（18/进程）时虽不会超 PG 100，但在单进程约 25 个并发请求线程下触发 `QueuePool limit of size 10 overflow 8 reached ... timeout 15.00` 池内排队超时。将测试 PG 调整为 `max_connections=300` 后同负载 0 错误。这直接给出两条必须同时满足的连接池配置铁律（已写入 `ops/SOP.md` 与 `ops/deploy/env.tenant.example`）。

## 4. 限流（429）验证结果

- 模式：单账号突发 `250` 个 `GET /api/v1/cases?limit=1` 请求（40 线程并发），`TEST_USE_FAKE_REDIS=0` 连接真实 Redis 共享计数。
- 实测结果：**HTTP 200 恰好 120 个，HTTP 429 恰好 130 个**，`observed_429=true`，首个 429 出现在第 **119** 个并发完成序列附近（并发下完成顺序与发序号略有交错，计数窗口阈值严格为 120），**5xx = 0**。
- 发现并修复的生产级问题（本轮压测副产品）：原 `get_redis()` 在未设置环境变量时默认 `TEST_USE_FAKE_REDIS="1"`，而生产 `docker-compose.prod.yml` 未覆盖该变量，导致多 worker 各自用进程内 `FakeStrictRedis` 计限流桶、防重放 nonce 跨进程不共享；原 ZSET 成员 `str(now)` 在同时间刻度请求下会互相覆盖丢计数。已修复为默认连接真实 Redis（仅显式 `TEST_USE_FAKE_REDIS=1` 用 Fake，单测/E2E 显式声明），ZSET 成员加 UUID 唯一后缀，并新增冻结时钟突发限流单测。另将中间件内同步 DB/Redis 调用改为 `run_in_threadpool` 执行，避免阻塞 async 事件循环。

## 5. Celery 队列并发验证结果

- 探针：独立队列 `lt_probe_q`、独立 Redis DB 15（不触碰业务队列），任务体 `time.sleep(0.5)`（不调用 LLM），`task_acks_late=True`，worker `--pool=threads --concurrency=4`，就绪 ping 通过后才计时。
- 调优后（`worker_prefetch_multiplier=8`）：**24/24 任务全部完成**，执行窗口耗时 **3.244s**（理论无重叠最小值 `ceil(24/4)×0.5 = 3.0s`），**实测并行因子 3.70**（理论上限 4.0），队列/结果键清理完成。
- 调优前对照（生产原默认 `worker_prefetch_multiplier=1` + `task_acks_late=True`）：同任务同并发实测 **10.105s**，**并行因子仅 1.19**（几乎退化为串行消费）。原因是 `acks_late` 下预取窗口仅 `concurrency×1` 条，消费确认往返限制在途任务交付。已将 `celery_prefetch_multiplier` 环境化（`CELERY_PREFETCH_MULTIPLIER`，默认 8），依托项目 SPEC 全流程幂等与 Redis 默认 `visibility_timeout=3600s`（大于管道任务 `time_limit=1800s`）保证安全。同时提示：Celery `task_reject_on_worker_lost=True` 下生产 Worker 在 Linux 默认 prefork 池，多进程并发同样受预取倍率影响。
- 仓库队列保护事实：默认 `worker_prefetch_multiplier`（调整后 8）、`task_acks_late=True`、默认超时 `celery_task_timeout=900s`（业务管道任务单独设置 soft 1500s / hard 1800s）、最大重试 3 次（指数退避上限 60s）、死信队列 `zjl.dlq`、LLM 超时 60s 与重试退避机制均已在压测 JSON `celery_config_facts` 落盘记录。

## 6. 本机瓶颈诊断小结

1. **数据库连接预算双向挤压（已在 100 并发复现并消除）**：池过大超 PG `max_connections`、池过小内部 QueuePool 排队超时。必须按公式联合配置。
2. **SQL/Redis 往返网络与事务提交开销**：本机宿主机→Docker 端口代理 RTT ~3ms（容器内网 ~0.6ms），单请求多次 SQL 往返加哈希链审计写入与事务提交，使单请求在本机需 ~85ms（低并发时 3 用户即约 35 RPS），并发上升后排队使 P50/P95 线性抬升。生产应使 API 与 PG/Redis 同内网（优先 Compose 内网服务名），并关注审计写入开销。
3. **审计与长路径字段限制（已修复）**：压测暴露 `audit_logs.action` `varchar(64)` 对含 36 位 ID 的 REST 路径（如 CRM 客户时间线 68 字符）报 `StringDataRightTruncation` 导致审计漏记，已在 `write_audit` 按列宽安全裁剪并保留完整 `request_path`；`case_documents.summary_embedding` ORM 类型由 `Text` 修正为 `VectorOrText()` 消除 PG `vector` 列插入 500；文书工作稿列表接口补充跨租户 404 归属校验。
5. **并发写审计导致哈希链分叉（已修复并经集成测试验证）**：压测库检查发现在 44,657 条审计中存在 11,859 个重复 `prev_hash`（多进程/线程并发读取同一链尾后各自插入），`verify_chain` 全链校验返回 False。已在 `write_audit` 中对 PG 启用事务级 advisory lock（`pg_advisory_xact_lock(hashtext('zjl_audit_chain_global'))`，会话内可重入、持锁至提交）串行化读尾与追加；新增 `test_hash_chain_pg_concurrent_append_no_fork`（8 线程 × 4 笔共 32 并发会话写链），在全新 PG16 数据库与真实 Redis（`TEST_USE_FAKE_REDIS=0`）下集成测试 **10/10 通过**。
4. **真实 LLM 未参与本次 HTTP 压测**：LLM 管道耗时（分钟级）由异步 Celery 队列承载，不应在同步请求线程中执行；上线后容量评估需用真实网关成本/延迟另测队列积压与并发上限。

## 7. 4C8G / 8C16G 扩容阈值（工程推导值，待目标 Linux 机型实测校准）

详见 `ops/SOP.md` 第五章《容量基线与扩容阈值（R4-03 SCALE-03）》：核心原则为按 100 案件/日业务量与 50 在线并发交互设计，关注 P95、PG 连接数、Redis 队列深度、CPU 与内存水位触发水平扩容或垂直升档。
