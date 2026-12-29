# 全 16-Agent 生产主图接入云知声真实 LLM 端到端实测报告

- 日期：2026-12-29
- 机器可读原始数据：`quality/reports/full_pipeline_real_llm_20261229.json`（含两轮完整用量与产物摘要，无密钥）
- 环境：一次性临时启动的 PG16（pgvector）、Redis 7、MinIO 容器 + 独立进程 Celery Worker（`threads` 池 `--concurrency=2`）+ 项目编译的 `build_production_graph`（LangGraph Postgres checkpointer）。测试结束后**临时容器全部销毁，未触碰用户已有容器/卷**。全程零 LLM Mock（由 `llm_usage_records.mock` 字段逐笔核验）。

## 1. 测试设置与诚实边界

- **LLM 档位**：全部指向官方云知声 MaaS `https://maas-api.unisound.com/v1`（`.env` 现有可用 `LLM_FALLBACK2_KEY`，非桌面文件中 401 无效的 `minekuai.cn` key）：
  - Round 1：LOW=`u2-flash`、MID=`u2-flash`、HIGH=`u2`；
  - Round 2：LOW=`u2-flash`、**MID=`u2-med`**、HIGH=`u2`；两轮兜底均为 `u2-flash` / `u2`。
- **密级**：案件 `level="internal"`。按 SPEC 铁律⑥，默认 `secret` 在未开启私有化本地模型时会被 `ensure_case_llm_allowed` 拒绝走公域 LLM，本次公域模型验证使用非涉密级别是正确合规路径。
- **向量检索（诚实声明）**：本机 Ollama 未启动，且云知声该网关无 `/embeddings`；测试在 `ENV=development` 下运行，`rag.embed()` 按代码设计回退到项目内置 **1024 维确定性字符 n-gram 向量**（`mock_embed`），向量空间一致、基于词面重合检索，但**不是神经语义向量**；所有 LLM 推理/抽取/起草调用均为真实云知声模型（`mock=False`）。
- **未执行律师终审后的交付恢复**：管道设计目标即在 `lawyer_desk` 律师终审 `interrupt` 处暂停（铁律⑤：未终审不交付），本轮验证到此节点为止（生产交付本身就必须人工审批，不应自动越权交付）。

## 2. 两轮实测结果对比

| 指标 | Round 1（未种法条库，安全降级验证） | Round 2（定向种入 57 条劳动相关法条 + 36 模板） |
|---|---|---|
| 管道墙钟耗时 | 195.37s | **165.29s** |
| 管道终态 | `degraded_to_human`（`degrade_reason = 法规检索无结果，降级人工检索`，案件 `blocked`） | **正常到达律师终审 interrupt**（`snapshot_next=["lawyer_desk"]`，`degraded=False`） |
| LLM 调用次数 | 7 | 7 |
| **Mock 调用数** | **0** | **0** |
| 主模型失败触发兜底次数 | 0 | 0 |
| JSON 解析失败次数 | 1（`u2` HIGH 档，经基类 `llm_json` 自动重试 1 次后成功） | **0** |
| 案由分类 / 风险等级 | 劳动合同纠纷 / high | 劳动合同纠纷 / high |
| 事实抽取质量 | 11 条事实、0 矛盾、0 无出处剔除 | **20 条事实、0 矛盾、0 无出处剔除** |
| 法条检索与引用 | **0 引用（KB 空）→ 触发防幻觉硬降级** | **8 条真实法条引用、0 引用违规**（准确命中未签书面合同二倍工资等规则） |
| 风险识别 / 文书起草 | 16 条风险（top critical）/ 起诉状 1148 字（不确定金额诚实留白） | 17 条风险（top high）/ 起诉状 736 字（`TPL_INDICTMENT`） |
| QAGate 质量门禁 | `passed=True` | **`passed=True`（0 失败门禁）** |
| Token 合计（输入 / 输出 / 总计） | 5,235 / 30,655 / **35,890** | 5,853 / 25,443 / **31,296** |
| 单次调用延迟 P50 / P95 / 最大 | 26.6s / 70.2s / 70.2s | 12.1s / 68.9s / 68.9s |
| `cost_cny` 估算值（**项目内置单价表口径，非云知声官方账单**） | 0.5646 元 | **0.4664 元** |

### 两个被真实运行证明的关键安全机制

1. **零法条绝不编法条（Round 1）**：在没有法条数据时，模型虽然能写出通顺的起诉状，但 Research 节点因引用为 0 触发硬降级 `法规检索无结果，降级人工检索` 并把案件置为 `blocked`，宁可转人工也不放行无依据法律结论。
2. **Human-in-the-loop 铁律⑤（Round 2）**：QAGate 全过后图没有自行交付，而是停在 `lawyer_desk` 的 `interrupt`（`snapshot_next=["lawyer_desk"]`）。注：因 LangGraph `interrupt` 在节点 `return` 前挂起，`lawyer_desk` 未完成的 Agent 不会出现在暂停时的 `agents_done` 中，审批后 resume 重跑该节点才会追加。

## 3. 抓出并已修复的生产 Bug（Celery 终态与待审通知漏判）

**现象**：Round 2 图已停在律师终审 `interrupt`，但 Celery 任务返回：
`{"status": "in_progress", "awaiting_lawyer": false}`，而不是代码已预留的 `"awaiting_lawyer_review"` / `True`。

**根因**：LangGraph `interrupt()` 抛出时当前节点尚未 `return`，`graph.invoke` 返回的 state 中**还没有 `lawyer_result`**（暂停信息在 `result["__interrupt__"]` 中）。而 `worker/tasks.py` 的 `_summarize` 和 `_awaiting_lawyer` 都只检查 `result["lawyer_result"]["awaiting_review"]`。

**实际影响**：
- 律师待办队列 `/workbench/queue` 走的是 `AgentRun` 表（`Agent.execute` 在 `interrupt` 前已提交 `result_json`），**待办队列本身能看到该案件**（未受影响）；
- 但 `_emit_pipeline_notifications` 依赖 `_awaiting_lawyer(result)` 判断后才会发送 `type="pending_review"`（“案件待律师终审”）通知 → **真实模型跑到终审挂起时，系统不会给律师/主任推送待审通知**；Celery 异步结果也误报为 `in_progress`。

**修复与验证**：
- `worker/tasks.py`：`_awaiting_lawyer` 增加对 `__interrupt__` 载荷（`Interrupt.value.type == "lawyer_review"`）的识别；`_summarize` 改为统一调用 `_awaiting_lawyer`。
- `tests/unit/test_production_graph.py`：新增 3 个测试（直接使用项目编译生产图跑到真实 `interrupt` 的返回值断言、非终审 interrupt/终态优先级用例、`pending_review` 通知发出断言），全部通过。此前旧代码在这组测试下复现了 `assert 'in_progress' == 'awaiting_lawyer_review'` 失败，修复后通过。

## 4. 模型选型、成本与工程观察

1. **`u2-med` 在 MID 档表现明显优于重推理档位**（本轮 4 次 MID 调用全部一次通过 JSON）：每次输出 252–1,424 tokens（对比 `u2-flash` 在复杂节点曾单次输出 4,486–8,858 tokens、`u2` 输出 5,349–13,010 tokens），延迟 3.5–12.1s，**推理链开销小**。建议将 `u2-med` 列为 MID（事实抽取/要素映射）候选；`u2-flash` 适合 LOW 高频节点（但复杂任务仍自带推理链，延迟约 23s/4.5k token）。
2. **`u2`（非 flash）重度思考链显著拉高时延**：单次 5,349–13,010 completion tokens、36.9–68.9s，且有偶发 JSON 解析失败（靠重试一次恢复，增加 ~39s 额外耗时）。若生产全量跑 HIGH 多节点，建议评估是否改用更轻推理模型承担部分 HIGH 节点，或实测官方计费单价后确认单案成本。
3. **成本单价口径提醒**：`LlmUsageRecord.cost_cny`（0.47–0.56 元/半链）是按项目 `observability/cost.py` 内置价格表估算的，**不是云知声官方对 `u2` 系列的实际计费单价**（本次云知声自研模型调用未发生欠费拦截，但具体免费额度/单价需在云知声控制台账单确认，确认后再代入 `unit_economics_r4.py` 精算）。
4. **可观测性小改进点（未在本轮改代码）**：`LlmUsageRecord.agent_name` 字段本次落库均为 `None`（仅有 `tier` 和 `model`），后续若需精确按 Agent 节点归因 token 成本，建议在上层调用用量记录时传入节点名。
5. **Embedding 不可达时的隐性耗时放大**：本机 Ollama 端口未监听时，Windows 每次连接尝试约 4 秒才回退 `mock_embed`，种入 57 条法条竟耗时 237s；即便种入后运行时每次向量检索也会多承担一次连接失败延迟。**生产必须保证真实 embedding 服务可用**（代码在生产会直接抛 `EMBED_UNAVAILABLE` 拒绝回退，但前提是部署方配了正确可达的向量端点）。

## 5. 后续仍需外部条件

- 云知声账户充值 / 确认官方 `u2` 系列单价后复测成本（第三方模型充值解锁）；
- 有效神经 Embedding 服务（生产 Ollama `bge-m3` 或可用向量 API）接入后重跑知识种子并做 R1-04/20 条引用可定位验收；
- Linux 4C8G 目标生产机全链压测（本机 Windows 跑的是 `threads` 池模拟管道，生产 Linux 容器为 `prefork`）；
- 生产服务器 `.env` 兜底链同步核查（本机已修复 402 欠费的 `antdigital` 兜底，生产机尚未远程改动）。
