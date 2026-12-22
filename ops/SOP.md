# 运维 SOP（SPEC 阶段五：故障分级响应 / 备份恢复 / 变更审批）

## 一、故障分级响应手册

### 分级定义

| 级别 | 定义 | 响应时限 | 示例 |
|---|---|---|---|
| **P0 致命** | 服务整体不可用 / 数据泄露风险 | 5 分钟响应，30 分钟恢复 | API 宕机、PG 不可达、Redis 宕机、涉密数据泄漏 |
| **P1 严重** | 核心功能受损，有绕行方案 | 15 分钟响应，2 小时恢复 | Agent 连续失败、熔断打开、队列堆积、门禁通过率骤降 |
| **P2 一般** | 局部功能异常或性能下降 | 2 小时响应，24 小时恢复 | 接口延迟升高、单案成本超预算、非核心告警 |

### 响应流程

1. **告警触达**：Prometheus AlertManager → 短信 + 邮件（P0/P1）；邮件（P2）
2. **定级确认**：值班工程师按上表确认级别，误报标记并记录
3. **失败安全优先**：P0/P1 首要动作是确认「降级人工」已生效（案件 blocked、无错误输出）——**系统设计保证故障时不产出错误法律结论**
4. **恢复动作**（按故障类型）：

| 故障 | 动作 |
|---|---|
| API 宕机 | `docker compose restart` api 容器；检查 wb_server.log/uvicorn 日志 |
| PG 不可达 | `docker compose ps` → `docker logs zjl-postgres`；连接数耗尽则重启；数据损坏走备份恢复（见下） |
| Redis 宕机 | 重启容器（限流/nonce/吊销缓存丢失可重建，不丢业务数据） |
| 模型网关 429/超时 | 系统自动重试+降级人工；检查网关余额/限流；必要时切换 LLM_*_BASE 到备用网关 |
| 熔断打开 | 查看 Grafana「熔断打开数」定位 Agent；修复依赖后熔断 5 分钟半开自动恢复 |
| 队列堆积 | 增派终审律师；检查是否 LLM 降级导致积压 |

5. **复盘**：P0/P1 必须 24 小时内出复盘（时间线/根因/改进项），归档至 `ops/postmortems/`

## 二、备份恢复 SOP

### 备份策略（已脚本化）

```bash
# 每日 02:00 全量备份（PG + MinIO + 配置）
bash infra/postgres/backup.sh          # pg_dump zjl_law + zjl_audit → backups/
```

- 保留策略：本地 7 天，异地（对象存储/离线介质）90 天
- **审计库（zjl_audit）单独备份**，与业务库分离保管（监管核查用途）

### 恢复演练（每月一次）

```bash
# 1. 停止写入（维护窗口）
docker compose stop

# 2. 恢复业务库
bash infra/postgres/restore.sh backups/zjl_law_YYYYMMDD.sql

# 3. 完整性校验（按序）
#    a. 审计哈希链：GET /api/v1/audit/verify → intact=true
#    b. 知识库向量：python -m backend.app.knowledge.seed（幂等重建）
#    c. 黄金测试集抽样：python quality/run_regression.py --level A,B
#    d. 健康检查：GET /api/v1/health → database/redis ok

# 4. 恢复服务
docker compose start
```

**RTO 目标 1 小时 / RPO 目标 24 小时**（每日备份）；演练记录归档 `ops/drill/`。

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
3. 灰度：先在测试环境（docker compose）验证 → 生产
4. 回滚：`git revert` + 数据库迁移 `alembic downgrade`（向后兼容设计）

### 提示词/本体/规则版本化

- 提示词：代码内常量，随 git 版本化
- 本体/法规/规则：知识库表带 version 字段，变更走种子脚本 + 回归验证
- 模型档位：`.env` 的 LLM_*_MODEL 变更即重大变更（需回归 FULL 抽样）

## 四、日常巡检清单（每日）

- [ ] Grafana 面板：QPS/错误率/延迟无异常
- [ ] 待终审队列深度 < 3
- [ ] 熔断打开数 = 0
- [ ] 门禁通过率 > 95%
- [ ] 备份任务成功（backups/ 有昨日文件）
- [ ] 单案成本 < 200 元
