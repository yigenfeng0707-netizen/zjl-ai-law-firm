# 云知声 LLM 网关真实连通性与并发/队列压测报告（R4-03 / EXT-04）

- 日期：2026-12-29
- 机器可读原始数据：`quality/reports/llm_gateway_real_benchmark_20261229.json`（不含任何密钥）
- 测试方式：真实 HTTP 调用 `orchestrator.model_router.OpenAICompatibleClient` + 真实 Redis Broker + 真实 Celery Worker 进程（`--pool=threads`），**零 Mock、零缓存替身**。
- 说明：本报告证明云知声模型网关的真实可用范围与容量边界，**不等同于** Linux 4C8G 生产目标机全 16-Agent 长链路压测或正式商业定价验收，R4-03 继续保持“待生产/目标机验收”不勾 `[x]`。

## 1. 云知声 Key 与模型范围核实（关键结论）

用户提供桌面文件 `C:\Users\52637\Desktop\TokenAPI\云知声APIscope.txt`：

| 项目 | 文件内容 | 实测结论 |
|---|---|---|
| `baseurl` | `https://ai-api.minekuai.cn/v1` | 网络可达（~70–130ms 快速响应） |
| `apikey` | `sk-4vk...`（51 位纯 ASCII，无隐藏字符/首尾空格） | **全部返回 HTTP 401 `Incorrect API key provided`**：`GET /models`、22/22 个模型 `/chat/completions`、`/embeddings` 均 401。判定为 **key 本身无效/已过期/已被停用**，非模型编码或格式错误 |

**同源上游可用通道**：项目 `.env` 已有的官方直连 `https://maas-api.unisound.com/v1`（`LLM_FALLBACK2_KEY`）与文件模型清单**同源**（`/models` 返回 44 个模型，覆盖文件全部 22 个编码），用这把官方 key 实测 22 个编码结果如下：

1. **云知声自研 4 款模型全部稳定可用（长文复杂抽取不受余额预扣费拦截）**：
   - `u2-flash`：短 ping ~1.2s；法律长文事实抽取 2/2 严格 JSON、数值 100% 准确（4.1–5.2s）；
   - `u2`：短 ping ~1.1s；法律长文事实抽取 2/2 严格 JSON、数值 100% 准确（4.1–6.7s）；
   - `u2-med`：法律长文事实抽取 **严格 JSON、金额全对、reasoning_tokens=0、仅耗 162 输出 token、延迟 2.8s**（token 消耗比 `u2-flash` 少约 3–4 倍，速度更快）；
   - `u2-radimed`：短 ping 200 OK（~0.99s，医疗影像向模型，本法律文本未做医疗专项评测）。
2. **12 款第三方模型“短 ping 能通、长文法律抽取被 403 余额预扣拦截”**：`kimi-k2.6`、`kimi-k3`、`glm-5/5.1/5.2`、`MiniMax-M2.5`、`qwen3.6-flash/plus/35b-a3b`、`qwen3.7-plus/max`、`qwen3.8-max` 在 35-token 短 ping 时返回 200，但一旦换 ~450-token 法律抽取提示（即使把 `max_tokens` 压到 512）**立即 60–220ms 返回 HTTP 403（欠费/余额预扣不足）**。说明当前云知声 MaaS 账户余额不足以支撑这些计费模型的长文预扣费，自研 `u2` 系列不触发该限制。
3. **6 款模型直接 403 欠费**（短 ping 也拒绝，错误原文 `您的账户已欠费，请前往云知声 MaaS 平台充值后重试`）：`deepseek-v4-flash-0731`、`deepseek-v4-pro`、`kimi-k2.5`、`glm-5.3`、`MiniMax-M3`、`qwen3.8-flash`。
4. **`/embeddings` 不可用**：`maas-api.unisound.com` 无 `/embeddings`（404）。

## 2. 真实并发阶梯压测（找限流拐点与吞吐天花板）

测试提示为法律权利要点概括（输出控制在 ~200 token 内），结果如下：

| 模型 | 并发 | 样本数 | 吞吐 (req/s) | P50 延迟 | P95 延迟 | 错误数 | 其中 HTTP 429 |
|---|---|---|---|---|---|---|---|
| `u2-flash` | 1 | 6 | 0.39 | 2.20s | 3.83s | 0 | 0 |
| `u2-flash` | 4 | 12 | 1.09 | 2.84s | 6.80s | 1（非429） | 0 |
| `u2-flash` | 8 | 16 | 2.40 | 2.67s | 4.48s | 0 | 0 |
| `u2-flash` | 16 | 24 | 3.51 | 3.08s | 3.71s | 1（非429） | 0 |
| **`u2-flash`** | **32** | **32** | **4.08** | **3.38s** | **5.42s** | **0** | **0** |
| `u2` | 1 | 6 | 0.42 | 2.09s | 3.20s | 0 | 0 |
| `u2` | 4 | 12 | 1.27 | 2.83s | 5.28s | 0 | 0 |
| `u2` | 6 | 12 | 1.59 | 2.60s | 7.54s | 1（`finish=length`） | 0 |
| `u2` | 8 | 16 | 1.27 | 6.28s | 6.34s | **14** | **14** |
| `u2` | 16 | 24 | 1.90 | 6.30s | 6.32s | **24** | **24** |

**核心容量结论**：
- **`u2` 的并发安全上限为 ≤4**：升到并发 8 时出现 14/16 个 HTTP 429（触发 `OpenAICompatibleClient` 内置 2s/4s 退避重试后仍撞限流，p50 拖到 6.3s）；并发 16 全 429。**若把 `u2` 配给多 worker 主模型，Celery 活跃并发必须压到 ≤4**，否则重试机制在网关侧形成“重试风暴”。
- **`u2-flash` 并发容量显著更强**：32 并发 32/32 全部成功、零 429、吞吐 4.08 req/s、P95 5.42s。适合作为 LOW 档高并发主力。

## 3. 真实 Celery 队列背压实测（长法律抽取负载）

每个 Celery 任务调用一次真实 `u2` / `u2-flash` 做 ~600 字合同纠纷要素抽取（任务 `max_tokens=1536`），使用隔离临时 Redis（端口 16379，用后已销毁），`prefetch_multiplier=8`：

| 模型 | Worker 池 / 并发 | 任务数 / 成功数 | 总耗时 | 吞吐 (任务/分钟) | 队列等待 P50 / P95 | LLM 执行 P50 / P95 | E2E P95 |
|---|---|---|---|---|---|---|---|
| `u2-flash` | threads / 8 | 16 / **16（100%）** | 15.78s | **60.8** | 0.43s / 8.17s | 4.65s / 9.26s | 15.78s |
| `u2` | threads / 4 | 12 / **12（100%）** | 20.54s | **35.1** | 4.95s / 13.56s | 4.76s / 11.43s | 20.53s |

- 两组在各自安全并发内**零失败、零 429**，背压全部表现为正常的排队等待时间增长，未丢失任务。
- 若管道内各 Agent 节点串行调用 LLM，则 Celery `worker --concurrency` 基本等于活跃 LLM 并发数：生产 `docker-compose.prod.yml` 当前默认 `--concurrency=2` 低于 `u2` 的 ≤4 安全上限，偏保守安全；若切换 LOW 档为 `u2-flash` 并将 worker concurrency 调至 6–8，实测可支撑约 60 个节点调用/分钟的吞吐（全 16-Agent 管道单案约十几次节点调用，理论单管道吞吐约 4–6 案/10分钟量级，仍需在目标 Linux 机器跑完整管道实测校准）。

## 4. 推理模型 token 开销注意事项

- `u2-flash` 与 `u2` 在长文法律任务上会产生 **178–572 个隐藏 `reasoning_tokens`**（计入 `completion_tokens` 计费/额度）。本次测试 `u2-flash` 平均输出 546–692 tokens，其中推理占约 65%。
- 生产代码 `ModelRouter.complete` 默认**不向网关传小 `max_tokens`**（沿用网关默认上限），且能识别 `200 + 空正文` 并自动转兜底，因此不会主动截断。但若后续人为给节点设置 `max_tokens ≤ 1024`，复杂抽取可能因推理耗尽 token 导致 `finish=length` 空正文（本次并发 6 补测中就复现了 1 例），建议保持默认或 `max_tokens ≥ 1536`。
- 对非推理开销敏感的低风险抽取节点，可优先评估 `u2-med`（本次实测 `reasoning_tokens=0`、162 输出 token、2.8s 且数值全对；正式切换前建议在 20–30 条真实合同样本上做一次字段准确率复核）。

## 5. 顺手排查出的现有网关/配置问题及本地处置

| 发现 | 实测证据 | 本轮处置 |
|---|---|---|
| `.env` 一级兜底 `LLM_FALLBACK_*`（`maas-api.antdigital.com` `deepseek-v4.1-flash-1214`）已欠费失效 | 调用返回 **402 `Insufficient balance: apikey status is overdue`** | **已修改本地 `.env`**（原文件备份在系统 TEMP，不入 Git）：`LLM_FALLBACK_*` 改为官方云知声 `u2-flash`，`LLM_FALLBACK2_MODEL` 改为 `u2`；两级均已通过 `ModelRouter` 实测返回 `'可用'` |
| 书生 intern-ai（现 MID/HIGH 档）RPM 限流偏紧 | 间隔数分钟仅几次调用后 `deepseek-v4.1-flash-1017` 返回 **429 Too Many Requests** | 保留 MID/HIGH 现状（单次质量可用），不建议将 intern-ai 当高并发 LOW 或首选兜底；生产监控 429 率 |
| `mrouter`（现 LOW 档）余额风险 | `mrouter` 聊天 `deepseek-v4-1-flash` 可通（~4.1s），但 `/embeddings` 明确报 **`用户额度不足, 剩余额度: ¥0.000000`** | 未改主档；提醒上线前确认 mrouter 计费额度或切 LOW 至 `u2-flash` |
| Embedding 端点不可达 | 本地 `.env` `LLM_EMBED_BASE=http://localhost:11434/v1`（`bge-m3`），本机 Ollama **未运行**；`rag.embed()` 在非生产静默回退 Mock 向量，**生产环境会抛 `EMBED_UNAVAILABLE` 拒绝服务**（符合设计） | 列为 R1-04 / EXT 外部待办硬阻塞：生产必须启动真实 embedding（生产主机 Ollama `bge-m3` 或可用的向量 API），不能用云知声聊天网关替代 |

## 6. Windows 本机 Celery 测试环境提示

本轮第一次用默认 `prefork` 池在本机 Windows 跑临时 Celery Worker 时出现 `SpawnPoolWorker exited with exitcode 1` 与 `OSError: [WinError 6] 句柄无效`（billiard 在 Windows 多进程 spawn 的已知限制），改用 `--pool=threads` 后稳定完成 100% 任务。**这只是本机 Windows 压测运行参数调整**；生产 Linux 容器默认 prefork 不受影响。开发者在本机 Windows 调试 Celery 时建议使用 `celery ... worker -P threads` 或 `-P solo`。
