# D0-08 4C8G 限资源整案排队预校准压测报告（真实 LLM）

> **口径声明**：**本机 4C8G 限容器模拟，非正式生产验收**。

- 执行日期：2026-12-29T12:43:43+0800
- 实测开始时代码 commit SHA：`6bbdccb073802fb47807fa5ab0bd68d96fd61792`（开测时 tracked 工作区干净：`True`；容器内挂载源码运行）
- Docker Server：29.10.2；宿主机逻辑 CPU：18；Docker VM 可见内存 GiB：7.62
- 临时容器 cgroup 配额实测总和：CPU `4.0` 核 / 内存 `8192.0` MiB（各容器明细见 JSON 每档 `resource_limits_actual.containers`，共 5 个容器全部实测一致）
- 模型配置：LOW=`u2-flash`、MID=`u2-med`、HIGH=`u2`，网关 `maas-api.unisound.com`；兜底槽位1=`u2-flash`（同网关 `u2-flash`）；Embedding=`BAAI/bge-m3`（网关 `api.siliconflow.cn`）
- Worker 参数：`CELERY_PREFETCH_MULTIPLIER=1`、`task_acks_late=True`、LLM 单次超时 `120.0`s、API 限流 `120` 次/分/用户、`PKULAW_ENABLED=false`
- 投递方式：HTTP `POST /api/v1/workbench/cases/start`（`level=internal`，合成脱敏民商事纠纷文本，非涉密、不直插业务库建案）；每档并发突发投递 `8` 案，账号池 `8` 个已复核律师账号轮询，档位超时 `1500.0`s。
- 知识库初始化：`seed_knowledge` 新增向量块 `1234` 个（库内总块 `1234`），真实 bge-m3 批量 HTTP 预取向量 `150` 批，预取 `17.18`s + 种子写库 `33.45`s，`mock_embed` 回退 **0 次**。
- Celery 暂停数与 PG `LawyerDeskAgent` 成功案件数交叉核验：全部档位一致 = `True`。

## 1. 分档实测核心指标对比

| Worker 并发 | 投递数 | HTTP 200 接受数 | 到达 lawyer_desk 数 | 成功率(占投递) | 入队→终审暂停 P50(s) | 入队→终审暂停 P95(s) | 时延样本数 | 应用 HTTP 429 数(占比) | 模型网关 429 数(占 chat 响应) | Broker 队列峰值 LLEN | 队列清空时间(s) | 全部任务落定时间(s) | LLM fallback 次数 | LLM mock 次数 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2 | 8 | 8 | 7 | 87.5% | 346.56 | 501.23 | 7 | 0 (0.0%) | 0 (0.0%) | 6 | 369.95 | 502.56 | 0 | 0 |
| 4 | 8 | 8 | 5 | 62.5% | 213.65 | 255.82 | 5 | 0 (0.0%) | 0 (0.0%) | 4 | 163.81 | 418.61 | 1 | 0 |
| 8 | 8 | 8 | 4 | 50.0% | 109.06 | 165.18 | 4 | 0 (0.0%) | 0 (0.0%) | 0 | 1.01 | 191.67 | 0 | 0 |

## 2. 指标口径与交叉核验说明

1. **到达 `lawyer_desk` 判据**：Celery 任务 `SUCCESS` 且返回 `awaiting_lawyer=True`（或 `status=awaiting_lawyer_review`）。同时用 PG `agent_runs` 中 `LawyerDeskAgent` 且 `status='success'` 的去重案件数做数据库侧交叉核验（见 JSON `pg_crosscheck`）；未终审前 `DeliveryAgent` 不运行。其余落定的案件在本次结果中以 `outcome=degraded_to_human` 记录（门禁未过/降级转人工分支）。
2. **入队到终审暂停耗时**：每案从 HTTP `start` 响应确认入队完成（宿主机单调时钟）到首次轮询观测到上述暂停终态的间隔，轮询间隔 `2.0`s（含最大约一个轮询周期的观测粒度误差）；P50/P95 只在实际到达终审暂停的案件上计算（见“时延样本数”列）。
3. **HTTP 429 区分两类**：① 应用层 API HTTP 429 = 压测客户端对 API 发起请求实际收到的 HTTP 429（本测试业务请求仅为 `/workbench/cases/start` 投递，占比分母为 API 总请求数）；② 模型网关 429 = worker 进程 httpx 访问日志中 `/chat/completions`（或 `/messages`）返回 HTTP 429 的响应次数，分母为 worker 日志中观测到的 chat HTTP 响应总数。`OpenAICompatibleClient` 单次逻辑调用遇 429/502/503/504 最多退避重试 3 次，主网关非 429 失败（如推理模型偶发空正文 ValueError 或超时）也会触发兜底：本次并发 4 档 `LLM fallback 次数=1` 但模型 HTTP 429 为 0，即属非 429 主网关失败后由 `u2-flash` 兜底成功，脚本另记录 `primary_fallback_trigger_count` 与 `primary_429_exhausted_events`。
4. **队列口径**：`queue_peak_length` 为 Redis broker 就绪队列 `LLEN default` 峰值（不含已被 worker 拉取的未确认消息）；同时记录 `unacked_in_flight_peak`（`HLEN unacked` 已投递未确认消息峰值）与 `broker_queue_clear_seconds`（自档内首次投递起至 `LLEN default` 归零的秒数）。档位预取倍数 `CELERY_PREFETCH_MULTIPLIER=1`：在 concurrency=8 时 8 个任务被 8 个 worker 槽位立即全部拉走（`unacked` 峰值 8、`LLEN` 峰值 0、队列 1.01s 即清空），说明背压不在 broker 堆积而在 LLM 执行段；因此必须结合 `all_tasks_settled_seconds`（全部案到达终态的墙钟）与成功率共同定容。
5. **容器隔离与清理**：本测试使用独立 compose project 与全新临时数据卷，与宿主机任何既有容器/数据卷隔离；测试结束后已执行清理：`docker_compose_down_done=True`，临时目录已删除：`True`，残留容器数：`0`。

## 3. 实测现象解读（由上方 JSON 数据动态生成，不美化成功率）

- **分档成功率与结局分布**：并发 2 成功率 87.5%（7/8），结局 `{'awaiting_lawyer_review': 7, 'degraded_to_human': 1}`；并发 4 成功率 62.5%（5/8），结局 `{'awaiting_lawyer_review': 5, 'degraded_to_human': 3}`；并发 8 成功率 50.0%（4/8），结局 `{'degraded_to_human': 4, 'awaiting_lawyer_review': 4}`。未到达 `lawyer_desk` 的案件进入降级/其他终态（`degraded_to_human` 对应流程降级转人工、案件标记 `blocked`），未计入已暂停时延样本。
- **高并发档 P50/P95 严禁脱离样本数解读为“加速”**：并发 2 P50=346.56s / P95=501.23s（仅 7 个到达样本，落定总耗时 502.56s，折算到达终审吞吐 50.14 案/小时）；并发 4 P50=213.65s / P95=255.82s（仅 5 个到达样本，落定总耗时 418.61s，折算到达终审吞吐 43.0 案/小时）；并发 8 P50=109.06s / P95=165.18s（仅 4 个到达样本，落定总耗时 191.67s，折算到达终审吞吐 75.13 案/小时）。当高并发档到达率下降时，P50/P95 只反映幸存到达案件的子集分布，定容必须同时看到达率与总落定时间。
- **降级具体原因字段的可观测性边界（如实披露）**：脚本归档了每案终态 `outcome`、模型网关 HTTP 状态分布与 `LlmUsageRecord` 汇总，但未把每案 LangGraph checkpoint 的 `degrade_reason`/`errors` 文本持久化导出（临时库随测试结束销毁），因此**不臆测具体卡在哪一条门禁子项**。后续 R4-03 正式验收建议将每案 `degrade_reason` 加入 `pg_crosscheck` 落盘字段。
- **模型 HTTP 429 观测值**：各档 chat HTTP 响应分布为 并发 2 观测到 61 个 chat 响应、HTTP 429=0、HTTP 状态分布 `{'200': 61}`、主网关兜底触发 `0` 次；并发 4 观测到 62 个 chat 响应、HTTP 429=0、HTTP 状态分布 `{'200': 62}`、主网关兜底触发 `1` 次；并发 8 观测到 64 个 chat 响应、HTTP 429=0、HTTP 状态分布 `{'200': 64}`、主网关兜底触发 `0` 次。真实 16 Agent 管道内 HIGH 档 `u2` 调用被检索/草稿等中间节点自然错峰，可能不形成瞬时齐射；这与“单模型并发齐射基准测试”的 429 触发条件不同，生产若批量整点同步唤醒仍可能触发网关 429，需保留队列削峰与网关限流。

## 4. 诚实边界

- 本报告全部数据来自真实 LLM + 真实向量接口与真实 HTTP/Celery/PG/Redis，但运行环境为 **本机 4C8G 限容器模拟，非正式生产验收**（CPU/内存 cgroup 限额模拟，非客户正式 Linux 4C8G 服务器，亦非 100 案件/日生产验收；生产仍需按 DS-07/D2/D3 完成目标机实测）。
- 每档样本量为有限合成案件（非真实授权案卷），案件只推进到律师终审暂停、不执行律师批准与正式交付；成功率不代表法律内容准确率。
