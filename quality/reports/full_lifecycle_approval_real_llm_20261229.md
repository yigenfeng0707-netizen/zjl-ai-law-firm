# 真实 LLM + 真实 bge-m3 全链路律师审批恢复与用量归因验证报告

- **日期**：2026-12-29
- **代码基线**：HEAD `3b77ebe` 之后叠加本轮 `LlmUsageRecord.agent_name` 上下文归因改动
- **测试环境**：本机隔离临时 Docker 容器（PostgreSQL 16 + pgvector :15432、Redis 7 :16379、MinIO :19000，验证结束后已全部 `docker rm -f` 清理，不触碰任何用户既有容器与数据卷）
- **执行栈**：真实 HTTP 客户端 → uvicorn API（`127.0.0.1:18080`）→ Celery Worker（Windows `-P threads`）→ LangGraph PostgresSaver checkpoint → HTTP 终审接口在 API 进程内跨进程恢复执行
- **真实外部模型**：
  - LLM（云知声官方直连 `https://maas-api.unisound.com/v1`）：LOW=`u2-flash`、MID=`u2-med`、HIGH=`u2`，两级兜底 `u2-flash`/`u2`
  - Embedding（硅基流动 `https://api.siliconflow.cn/v1`）：`BAAI/bge-m3`（1024 维）
- **数据与原始证据**：`quality/reports/full_lifecycle_approval_real_llm_20261229.json`

## 1. 结论摘要（全部实测通过）

| 验证项 | 实测结果 | 结论 |
|---|---|---|
| 全量知识种子真实 `bge-m3` 向量（批量预取加速） | 1,234 个知识块全部真实向量、0 Mock 回退；总耗时 **71.74s**（其中 35 次批量接口预取 1,119 条法条向量仅 **16.66s**，其余 115 条风险/判例块逐条补齐；库内写入 53.73s） | 通过（较串行单条 297.23s 提速约 4.1 倍） |
| 登录与防重放/CSRF 安全头 | `POST /api/v1/auth/login` → HTTP 200；写请求携带 `Authorization: Bearer` + `X-CSRF-Token` + 每请求唯一 `X-Request-Nonce` | 通过（缺少 Nonce 时接口真实返回 400 `MISSING_NONCE`，防重放门禁生效） |
| HTTP 建案入队到律师终审暂停 | `POST /workbench/cases/start` → HTTP 200 `queued=true`；Celery 异步执行 **110.39s** 到达 `LawyerDeskAgent` 并落成功 `AgentRun` | 通过 |
| 待审通知（上一批修复回归） | PG `notifications` 表落库 `pending_review` 通知 **1 条** | 通过 |
| 铁律⑤：未终审不交付 | 暂停时 `AgentRun` 仅含前 12 个 Agent（Intake 至 LawyerDeskAgent），**`DeliveryAgent` 未执行**（`not_delivered_before_approval=True`） | 通过 |
| HTTP 律师终审通过恢复后半程 | `POST /workbench/cases/{case_id}/approve`（`action=approved`）→ **HTTP 200、2.33s**；返回 `delivered=true`、`delivery_id=dlv_b6f705d50de243c984539e0e448e3866`、`case_status="delivered"`、`agents_done` 覆盖全部 **16/16 个 Agent**；并自动创建 3 日内回访任务 `followup_id=fup_5790f794cdbe4e1193a578c5ec75ec0f` | 通过（首次闭环到达交付） |
| 交付后状态与节点 | 数据库 `cases.status="delivered"`；`DeliveryAgent`、`CaseOpsAgent`、`FinanceAgent`、`LearningAgent` 全部 `status="success"`（后半程为确定性规则/落库逻辑，无额外 LLM 调用，故恢复仅 2.33s） | 通过 |
| `LlmUsageRecord.agent_name` 精确归因 | 7 次真实 LLM 调用 **`missing_agent_name_count=0`**（100% 非空归因到节点），`mock_calls=0`、`fallback_calls=0`，总 token **16,700**，项目内置单价估算 **0.1941 元**（非官方账单） | 通过（新代码在真实 Celery 子进程生效） |
| 审计哈希链完整性（全链 + 增量锚定） | 审批前最大审计 ID 记为锚点 `after_id`：全链 `verify_chain` → `(True, 4, [])`；增量 `verify_chain(after_id=锚点)` → `(True, 2, [])`（返回元组含义为 `(是否完整, 校验条数, 断点id列表)`） | 通过（终审动作新增 2 条审计记录增量校验完整） |

## 2. `LlmUsageRecord.agent_name` 归因修复方案

前轮 3 次全管道真实压测中，`llm_usage_records.agent_name` 全为 `NULL`，只能按模型档位粗估节点消耗，无法精确回答“哪个 Agent 最烧 token”。

本轮采用项目既有 `observability/context.py` ContextVar 机制最小侵入实现（不修改 `ModelRouter.complete` 签名，兼容既有 monkeypatch 与第三方调用）：

1. `backend/app/observability/context.py`：新增 `current_agent_name: ContextVar[str]`（默认 `""`）。
2. `backend/app/agents/base.py`：`BaseAgent.execute` 与现有 `current_case_id`/`current_trace_id` 在同一位置成对 `set(self.name)` 与 `finally reset(token)`，保证正常结束与抛异常都不会泄漏上下文。
3. `backend/app/observability/cost.py`：`record_llm_usage` 在显式传入 `agent_name` 缺省时读取 `current_agent_name.get()`，显式参数优先级不变。

### 本轮单案节点级归因明细（7 次真实 LLM 调用）

| Agent 节点 | 调用次数 | 总 Token 消耗 | 节点墙钟耗时（含检索/DB） |
|---|---:|---:|---:|
| IntakeAgent | 1 | 567 | 3,527 ms |
| FactAgent | 1 | 1,102 | 6,072 ms |
| OntologyAgent | 1 | 4,194 | 23,763 ms |
| ResearchAgent | 1 | 1,429 | 5,566 ms |
| RiskAgent | 1 | 2,784 | 19,655 ms |
| DraftAgent | 1 | 2,271 | 8,546 ms |
| RedTeamAgent | 1 | 4,353 | 28,532 ms |
| **合计** | **7** | **16,700** | —（整案暂停前 110.39s） |

（ConflictAgent / TriageAgent / QAGateAgent / LawyerDeskAgent / DeliveryAgent / CaseOpsAgent / FinanceAgent 在本案为规则/状态机判定未发起 LLM；LearningAgent 为结果落库。）

## 3. 门禁与测试证据

- `ruff check backend orchestrator worker`：通过。
- `ruff format --check backend orchestrator worker`：117 文件全部通过。
- 新增 2 个单测（`tests/unit/test_r3_observability.py`）覆盖：ContextVar 设置/复位、显式与上下文优先级、`BaseAgent.execute` 正常与异常路径上下文复位。
- 全量单元测试：`pytest tests/unit -m unit` **285 passed**，总覆盖率 **82%**（高于 70% 门禁）。

## 4. 诚实边界

- 本轮验证发生在本机隔离临时库与真实外部模型网关（云知声 `u2-flash`/`u2-med`/`u2`、硅基流动 `bge-m3`）组合下，**尚未在客户生产数据库或生产 Linux 4C8G 服务器上执行**；`TODO_V3.0.md` 中 R1-03/04/06、R4-03 等外部依赖项继续保持不勾 `[x]`。
- 云知声 `u2-med` / `u2` 存在推理思考 token，且账户 6 款第三方模型 403 欠费、12 款余额预扣不足的问题仍需用户侧充值/开通（本地与生产兜底均只能用云知声自研 `u2` 系列）。
- 报告中的成本金额均按项目内置档位单价估算，非云知声官方账单。
