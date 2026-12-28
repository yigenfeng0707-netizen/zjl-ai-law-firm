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
