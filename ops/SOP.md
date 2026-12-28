# 运维 SOP（SPEC 阶段五：故障分级响应 / 备份恢复 / 变更审批）

## 一、故障分级响应手册

### 分级定义

| 级别 | 定义 | 响应时限 | 示例 |
|---|---|---|---|
| **P0 致命** | 服务整体不可用 / 数据泄露风险 | 5 分钟响应，30 分钟恢复 | API 宕机、PG 不可达、Redis 宕机、涉密数据泄漏 |
| **P1 严重** | 核心功能受损，有绕行方案 | 15 分钟响应，2 小时恢复 | Agent 连续失败、熔断打开、队列堆积、门禁通过率骤降 |
| **P2 一般** | 局部功能异常或性能下降 | 2 小时响应，24 小时恢复 | 接口延迟升高、单案成本超预算、非核心告警 |

### 响应流程

1. **告警触达**：生产轻量监控 `ops/monitor/check_prod.sh`（cron 每分钟）→ `ALERT_WEBHOOK_URL`（企业微信/钉钉等）或本地告警日志 `/var/log/zjl-monitor-alerts.log`；Prometheus/Grafana 为开发/扩容后可选能力
2. **定级确认**：值班工程师按上表确认级别，误报标记并记录
3. **失败安全优先**：P0/P1 首要动作是确认「降级人工」已生效（案件 blocked、无错误输出）——**系统设计保证故障时不产出错误法律结论**
4. **恢复动作**（按故障类型）：

| 故障 | 动作 |
|---|---|
| API 宕机 | `docker compose restart` api 容器；检查 wb_server.log/uvicorn 日志 |
| PG 不可达 | `docker compose ps` → `docker logs zjl-postgres`；连接数耗尽则重启；数据损坏走备份恢复（见下） |
| Redis 宕机 | 重启容器（限流/nonce/吊销缓存丢失可重建，不丢业务数据） |
| 模型网关 429/超时 | 系统自动重试+降级人工；检查网关余额/限流；必要时切换 LLM_*_BASE 到备用网关 |
| 熔断打开 | 查看 `/api/v1/metrics` 或日志中的熔断指标定位 Agent；修复依赖后熔断 5 分钟半开自动恢复 |
| 队列堆积 | 增派终审律师；检查是否 LLM 降级导致积压 |

5. **复盘**：P0/P1 必须 24 小时内出复盘（时间线/根因/改进项），归档至 `ops/postmortems/`

## 二、备份恢复 SOP

### 备份策略（已脚本化）

```bash
# 每日 02:00 定时备份（生产主机，crontab/systemd timer）
cd /opt/zjl-law-firm && bash ops/backup/backup_prod.sh   # pg_dump zjl_law + zjl_audit → backups/ + SHA256 清单
# 异地：配置 ZJL_BACKUP_REMOTE（rclone 远端）后自动同步，保留 90 天
```

- 保留策略：本地 7 天，异地（对象存储/离线介质）90 天
- **审计库（zjl_audit）单独备份**，与业务库分离保管（监管核查用途）
- 备份脚本校验 gzip 完整性与文件大小，失败即退出非 0

### 恢复演练（每月一次）

```bash
# 在临时演练库恢复最新备份并校验（不影响生产库；zjl_law / zjl_audit 各跑一次）
bash ops/backup/drill_restore.sh zjl_law
bash ops/backup/drill_restore.sh zjl_audit

# 真实恢复（维护窗口，按需）：
# 1. docker compose -f docker-compose.prod.yml stop api worker
# 2. gunzip -c backups/zjl_law_YYYYMMDD_HHMMSS.sql.gz | docker exec -i zjl-postgres psql -U zjl_admin -d zjl_law
# 3. 完整性校验（按序）
#    a. 审计哈希链：GET /api/v1/audit/verify → intact=true
#    b. 知识库向量：python -m backend.app.knowledge.seed（先 dry-run，再按需重建向量）
#    c. 黄金测试集抽样：python quality/run_regression.py --level A,B
#    d. 健康检查：GET /api/v1/health → database/redis ok
# 4. docker compose -f docker-compose.prod.yml up -d api worker
```

**RTO 目标 1 小时 / RPO 目标 24 小时**（每日备份）；演练记录归档 `quality/reports/backup_drill_YYYYMMDD.md`。

## 三、变更审批 SOP

### 变更分级

| 类型 | 示例 | 审批 |
|---|---|---|
| 常规变更 | 提示词微调（已回归）、风险规则新增 | 技术负责人 |
| **重大变更** | 本体结构、门禁规则、Agent 编排图、模型档位切换 | 技术负责人 + 合规负责人 |
| 紧急变更 | 线上 P0/P1 修复 | 事后 24h 内补审批 |

### 变更流程（SPEC 1.4.2 版本化管控）

1. 变更单：说明范围/影响面/回滚方案
2. **回归门槛**：`pytest tests/unit` + `quality/run_regression.py --level A,B,C` 全绿
3. 灰度：先在 staging 验证 → 生产；发布用 `bash ops/deploy/deploy_prod.sh`（自动快照、备份、迁移、健康检查），发布前需 `bash ops/deploy/preflight.sh` 与 `bash ops/ci/gate.sh` 通过
4. 回滚：`bash ops/deploy/rollback_prod.sh`（代码+镜像回滚，≤5 分钟）；数据库迁移默认不自动 downgrade，若迁移不兼容则走备份恢复流程

### 提示词/本体/规则版本化

- 提示词：代码内常量，随 git 版本化
- 本体/法规/规则：知识库表带 version 字段，变更走种子脚本 + 回归验证
- 模型档位：`.env` 的 LLM_*_MODEL 变更即重大变更（需回归 FULL 抽样）

## 四、日常巡检清单（每日）

- [ ] 生产健康：`bash ops/deploy/smoke_prod.sh` 通过（健康/首页/legal/容器/备份文件）
- [ ] 监控告警无未处理异常；`/var/log/zjl-monitor-alerts.log` 无新增未处理项
- [ ] 待终审队列深度 < 3
- [ ] 熔断打开数 = 0（指标/日志）
- [ ] 门禁通过率 > 95%
- [ ] 备份任务成功（backups/ 有昨日文件且 SHA256 通过；异地同步正常）
- [ ] 单案成本 < 200 元（成本看板/日志统计）

## 五、容量基线与扩容阈值（R4-03 SCALE-03）

> 完整实测数据与原始 JSON 见 `quality/reports/load_test_baseline_20261228.md` 与 `quality/reports/load_test_r4_baseline_summary_20261229.json`。
> **声明**：现有数字实测于本机工作站（Intel Core Ultra 5 125H、15.7GB 内存、Windows + Docker Desktop，API 4 个 uvicorn worker、PG16/Redis7/MinIO 容器化且经宿主机映射端口访问，LLM 走 Mock）。下表 4C8G/8C16G 阈值为基于瓶颈证据的**工程推导阈值**，上线前须在目标 Linux 机型用 `scripts/load_test_r4.py` 复测校准。

### 5.1 本机基线结果摘要

| 场景 | 条件 | 结果（P50 / P95 / 可用性） |
|---|---|---|
| 50 并发混合业务 60s | 4 API worker，PG `max_connections=300`，池 `20+10` | P50 **1056.52ms** / P95 **2316.50ms**，**0 5xx / 0 429**（2690 全 200），新建案件 400 个零重号 |
| 100 并发混合业务 30s | 同上（PG 提至 300） | P50 **2030.59ms** / P95 **3669.87ms**，**0 5xx / 0 429**（1560 全 200），新建案件 233 个零重号 |
| 100 并发（PG 默认上限对照） | PG `max_connections=100`，4 worker × 池 `20+10` | `sorry, too many clients already` → 500×85 + 连接异常×77（**错误率 9.87%**） |
| 限流验证 | 单用户突发 250 请求，阈值 120/min（真实 Redis） | **120 放行 / 130 返回 429**，无 5xx（必须 `TEST_USE_FAKE_REDIS=0` 共享真实 Redis） |
| Celery 队列并发 | 并发=4，24 个 0.5s 探针任务，`task_acks_late=True` | 耗时 **3.244s**，并行因子 **3.70**（`prefetch=1` 旧默认仅 **1.19**；现默认 `CELERY_PREFETCH_MULTIPLIER=8`） |

### 5.2 连接池预算铁律（防打爆 PG 或池内排队）

1. **总连接上限约束**：`API_WORKERS × (DB_POOL_SIZE + DB_MAX_OVERFLOW) + CELERY_WORKER_DB_CONNS + 外部脚本/管理余量(≥15) ≤ PG max_connections`。
   - 默认 `docker-compose.prod.yml` 为 `--workers 2`，`DB_POOL_SIZE=12, DB_MAX_OVERFLOW=8`（20/进程）时 API 最多占 40 连接，远低于 PG 默认 100。
   - 若把 `API_WORKERS` 提到 **4** 并希望池在 100 并发下不内部排队（单 worker 池建议 30），必须把 **PG `max_connections` 提至 ≥200**（4 worker × 30 = 120，加 worker 与余量后仍 <200）。
2. **单进程池容量约束**：单进程 `DB_POOL_SIZE + DB_MAX_OVERFLOW` 应 ≥ 单进程峰值同时占用连接的请求线程数（目标 50 并发按 2 worker 约 25/worker 建议 ≥30；4 worker 约 13~25/worker 建议 20~30），避免 `QueuePool ... timeout 15.00` 错误。
3. **限流与防重放必须共享真实 Redis**：生产 `.env` 必须确认 `TEST_USE_FAKE_REDIS=0`（代码默认已改为真实 Redis），否则多 worker 各自进程内计桶，阈值成倍放大且 nonce 跨进程可重放。
4. **Celery 并发配置**：默认 `task_acks_late=True` + `CELERY_PREFETCH_MULTIPLIER=8`；Redis 默认 `visibility_timeout` 必须大于任务最长硬超时（默认 3600s > 管道任务 1800s）。

### 5.3 4C8G / 8C16G 容量与扩容触发阈值（工程推导值，待目标机实测校准）

业务容量前提：SCALE-03 业务量基准为 **100 案件/日**（8h 工作窗平均仅 0.0035 案/秒，峰值按 20 倍集中计约 0.07 案/秒；即使 LLM 全流程单案 5–15 分钟，3 个 Celery worker 并发槽位也可在日内消化）。因此容量瓶颈主要在**在线交互并发、数据库连接、队列积压与 LLM 网关限流**而非建案频率。

| 档位 | 推荐进程配置 | 适用规模（工程估算） | 扩容/升档触发阈值（持续 ≥5 分钟或连续 3 个周期触发） | 扩容动作 |
|---|---|---|---|---|
| **4C8G 单机**（小规模律所起步） | `API_WORKERS=2`、`DB_POOL_SIZE=12/DB_MAX_OVERFLOW=8`、PG `max_connections=100~150`、`WORKER_CONCURRENCY=4`、`CELERY_PREFETCH_MULTIPLIER=8` | 50 在线并发内、≤100 案件/日、同时在跑 LLM 管道 ≤8 条 | API CPU 均值 >70% 或容器 CPU 节流；业务接口 **P95 > 1.5s**（同网内网目标）或 P50 翻倍；PG 连接使用率 **>80%**；`default` Celery 队列积压 **>10 条** 且老任务等待 **>15 分钟**；PG 内存/缓存命中 <95% | 同机先把 `API_WORKERS` 调至 3–4（同步把 PG `max_connections` 提至 200 并核算池预算），或 Celery 并发上调（受 LLM 网关并发配额约束）；若宿主机 CPU/内存仍超水位则升 8C16G |
| **8C16G 单机**（中型律所/多部门） | `API_WORKERS=4`、`DB_POOL_SIZE=15/DB_MAX_OVERFLOW=15`（合计 120，PG `max_connections=300`）、`WORKER_CONCURRENCY=8` | 100 在线并发内、≤300 案件/日（峰值 LLM 并发 ≤20 需结合网关 RPM/并发上限确认） | 接口 P95 > 1.5s（内网）或错误率 >0.5%；PG 连接使用率 >75%；Celery 积压 **>30 条** 或队列等待 >20 分钟；宿主机可用内存 <20% 或 Swap 持续增长 | 拆分为 API 节点与 Worker 节点分离部署（横向加 worker 容器），数据库独立升档或引入 PgBouncer（连接池事务模式） |
| **多实例/共享多租户（≥3 家律所共用或 >8C16G 单机）** | Nginx/LB 后多 API 实例 + 独立 PG 主从/读写分离 + Redis 独立实例 + 独立 MinIO/OSS | 多租户规模化（R4 租户隔离已就绪，跨租户数据按 `tenant_id` 强制隔离） | 任一 API 实例 P95 持续超标且扩容单机进程无效；单租户批量导入挤占共享资源；PG IOPS 饱和 | 按租户分级迁移高负载租户到独享实例（`ops/deploy/docker-compose.tenant.yml` 支持独立实例前缀与端口）；横向增加 API 容器与 Celery worker 队列分组（案件管道与轻任务分队列） |

### 5.4 标准复测命令（目标 Linux 服务器）

```bash
# 1) 混合压测：50 并发 60s 与 100 并发 30s（脚本自建临时隔离租户 lt_* 并清理，--base-url 指向内网 API 或公网网关）
python scripts/load_test_r4.py --base-url https://<目标域名或内网IP> --mode mixed --concurrency 50 --duration 60 --ramp-seconds 5 --json-out quality/reports/load50_<日期>.json
python scripts/load_test_r4.py --base-url https://<目标域名或内网IP> --mode mixed --concurrency 100 --duration 30 --ramp-seconds 5 --timeout 60 --json-out quality/reports/load100_<日期>.json
# 2) 限流与队列验证（队列测试默认在 Redis DB 15 上跑探针并清理）
python scripts/load_test_r4.py --base-url http://127.0.0.1:8000 --mode rate-limit --burst 250 --concurrency 40
python scripts/load_test_r4.py --mode celery-queue --queue-tasks 24 --queue-concurrency 4 --redis-db 15
```

注意：压测前确认目标环境 `TEST_USE_FAKE_REDIS=0`（否则单进程/多进程限流验证结果失真）；压测账号使用独立临时租户避免污染生产案件统计。
