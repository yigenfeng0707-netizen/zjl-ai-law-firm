# 硅基流动 `bge-m3` 真实向量种子、官方 `verify_rollout` 验收与全管道端到端验证报告

- 日期：2026-12-29
- 关联机器可读报告：
  - `quality/reports/kb_real_embedding_verify_rollout_20261229.json`（官方 `verify_rollout --sample 20` 完整输出 + 种子与语义检索详情）
  - `quality/reports/kb_real_embedding_and_pipeline_20261229.json`（汇总 + 第三轮真实管道与通知落库证据）
- 验证环境：一次性临时启动的 PG16（pgvector，独立端口 15432）、Redis 7（16379）、MinIO（19000）容器 + 独立进程 Celery Worker。测试后临时容器已全部销毁，**未触碰用户已有容器和数据卷**。

## 1. 结论速览

| 验收项 | 实测结果 | 说明 |
|---|---|---|
| Embedding 接口连通与维度 | `BAAI/bge-m3` 1024 维，`bge-large-zh-v1.5` 同为 1024 维 | 与 PG `vector(1024)` 完全一致，无需改表维度 |
| 生产严格模式种子（零 Mock） | **PASS**（1,234 个知识块全部使用真实 `bge-m3` 向量） | 在 `ENV=production` 下执行，代码遇向量接口异常会直接抛 `EMBED_UNAVAILABLE`，绝不回退 Mock |
| 官方 `verify_rollout --sample 20` | **PASS**（CLI 退出码 **0**，`passed=true`、`citation_all_ok=true`、`failures=[]`） | 全部规模阈值达标；20/20 引用抽样核验通过且带来源链接 |
| LAW-01 发布策略守卫 | **生效**（北大法宝 228 条 100% 为 `draft`，0 条被发布；官方源 891 条 `published`；检索守卫 0 违规） | 双人复核发布流程仍需在运营后台真实执行 |
| 真实神经向量语义检索回归 | 6 个口语化法律问题全部返回有效现行法条（每条 top-3 非空） | 典型命中精度高，见 §3 诚实分析 |
| 全管道（真实向量 + 真实 LLM） | **PASS**：150.54s 到达 `lawyer_desk` 终审暂停，8 条法条引用 0 违规，QAGate 通过 | 全程 LLM `mock=0`、Worker 日志向量 `mock` 回退告警 **0** 次 |
| 上轮修复的待审 Bug 实跑复核 | **已实证修复生效** | Celery 返回 `status="awaiting_lawyer_review"`、`awaiting_lawyer=True`；PG `notifications` 表真实写入 1 条 **“案件待律师终审”**（`pending_review`）通知 |

**诚实边界（重要）**：本次种子导入与向量重建是在**隔离临时 PG 库**上完成的，**尚未在客户/线上生产库执行**，也未完成生产双人复核运营动作（`TODO_V3.0.md` 的 R1-03 / R1-04 / R1-06 继续保持未勾 `[x]`，待生产窗口实跑并签字）。`verify_rollout` 的 20 条确定性抽样验证了本地库条文与来源溯源链完整性，属于**自动溯源核验**，律师人工逐条法律适用性复核仍建议按 R1-06 流程补签。

## 2. 种子规模与 LAW-01 发布策略数据

- 种子命令口径：`seed_knowledge(..., only="laws,law_versions,ontology,precedents,risk_rules,templates", rebuild_embeddings=True, commercial_as_draft=True, batch=32)`（`commercial_as_draft=True` 对应“官方源 published 基线、法宝/商业源 draft 待复核”策略）。
- 向量化统计：共调用硅基流动 `/embeddings` **1,240 次**（含 1,234 个知识块向量构建 + 6 条检索测试 query），消耗 **105,130 tokens**，种子墙钟耗时 **297.23s**（约 4.2 块/秒，串行单条请求模式）。
- 来源发布态分布（直接 SQL 核查）：
  - `source='北大法宝'`：**`draft` = 228 条，published = 0**（商业采集源被正确隔离在草稿区）；
  - 官方/人工基线来源：**`published` = 891 条**。
- `verify_rollout` 规模核验（全部超过阈值）：
  - 现行有效法条 `effective_laws = 884`（阈值 ≥400）；去重有效法律 `distinct_effective_laws = 134`（阈值 ≥100）；
  - 版本链 `law_versions = 130`（≥100）；判例库总量 `precedents_total = 52`（≥50）；已发布模板 `templates_published = 36`（≥30）；
  - 已发布启用风险规则 `risk_rules_published_enabled = 63`（≥50）；本体实体 `43`（≥40）、本体关系 `22`（≥10）；向量块 `kb_chunks = 1,234`。
- `verify_rollout` 返回的 2 条 warning 均为**设计内待复核提醒**而非失败：
  1. `存在 228 条草稿/未发布法条，需运营复核后发布`（正是北大法宝 draft 隔离的结果）；
  2. `判例发布态 2/52，未发布条目不会参与检索（双人复核后发布）`（商业判例默认 draft，只有 2 条基线判例预发布）。
- 发布态守卫抽样（关键词“合同/劳动/赔偿/法律”各查 50 条）：`guard_violations = []`，未发布/非现行法条零泄露。
- 20 条引用抽样：按确定性排序抽取前 20 条现行有效 `published` 法条，`verify_citation` **20/20 `ok=True`**，且 20/20 具备来源（如国家法律法规数据库官方链接 `https://flk.npc.gov.cn/detail?id=...`）。完整 20 条明细见 `kb_real_embedding_verify_rollout_20261229.json`。

## 3. 真实 `bge-m3` 语义检索质量观察（诚实记录）

6 个日常口语化法律咨询问题各取 top-3，全部返回 `validity='effective'` 的官方法条。代表性命中：

| 用户口语问题 | top-1 命中法条 | 余弦相似度得分 | 准确度评价 |
|---|---|---|---|
| 公司没签劳动合同可以要求二倍工资吗 | **《劳动合同法》第八十二条** | 0.7500 | 精准命中二倍工资核心条文 |
| 合同约定的违约金太高法院能调低吗 | **《民法典》第五百八十五条** | 0.7111 | 精准命中违约金调整条文 |
| 拖欠工资几个月如何解除劳动合同要补偿 | 《劳动合同法》第四十条（无过失性辞退预告条款） | 0.7294 | **相关但非最优**：最佳目标应是第 38 条（被迫解除）与第 46 条（经济补偿），第 40 条为相邻语义召回 |

说明：神经向量（`bge-m3`）相比此前开发回退的字符 n-gram 向量，对“没签劳动合同→二倍工资”“违约金太高→调低”等口语到法言法语的映射提升明显；但个别多要件口语问题（解除理由 + 补偿金）top-1 落在相邻条文属正常召回现象，管道内 `ResearchAgent` 会检索多条并交叉引用（本次第三轮管道在完整知识库下产出 8 条引用、0 引用违规）。正式生产若需进一步提升劳动场景精排，可在 R2 评测集阶段加 reranker 评测，非本轮阻塞项。

## 4. 第三轮全管道实测（真实 bge-m3 向量 + 真实云知声 LLM）

- 模型档位：LOW=`u2-flash`、MID=`u2-med`、HIGH=`u2`，兜底 `u2-flash`/`u2`（与 Round 2 保持一致便于横向对比，仅将向量从字符 n-gram 替换为真实 `bge-m3` 神经向量，并带上了本轮 `worker/tasks.py` 修复代码）。
- 关键指标对比：

| 指标 | Round 2（n-gram 向量回退 + 旧 worker 摘要） | Round 3（**真实 bge-m3 向量 + 修复后 worker**） |
|---|---|---|
| 管道墙钟耗时 | 165.29s | **150.54s**（↓8.9%） |
| 到达终态 | `lawyer_desk` interrupt（任务误报 `in_progress`） | `lawyer_desk` interrupt，**任务正确返回 `status="awaiting_lawyer_review"`、`awaiting_lawyer=True`** |
| `pending_review` 待审通知落库 | **0 条**（原 Bug 漏发） | **1 条真实落库**（标题“案件待律师终审”，正确投递到 `lawyer` 角色测试用户） |
| LLM Mock / 兜底 / JSON 解析失败 | 0 / 0 / 0 | **0 / 0 / 0** |
| Worker 向量回退 Mock 告警 | 有（向量端点未配好） | **0 次**（全部走真实 `bge-m3` 检索） |
| 法条引用 / 引用违规 | 8 / 0 | **8 / 0** |
| QAGate | 通过 | **通过（0 失败项）** |
| Token（输入 / 输出 / 总计） | 5,853 / 25,443 / **31,296** | 5,372 / 17,243 / **22,615**（总 token **↓27.7%**） |
| 项目内置单价表估算成本 | 0.4664 元 | **0.3807 元**（非官方账单，仅横向对比） |
| 分模型输出 token 消耗 | — | `u2-med` 4 次共 **1,616**；`u2-flash` 1 次 **330**；`u2` 2 次 **15,297** |

- **模型效率结论进一步明确**：`u2-med` 承担 4 次 MID 节点只用 1,616 输出 token（平均 404 token/次）且全部一次通过 JSON；`u2` 仅 2 次 HIGH 节点却消耗 15,297 输出 token（占全案输出 token 的 **88.8%**）。后续若要继续压单案耗时与成本，最有效杠杆是**减少 `u2` 重推理模型的调用次数或限制其任务场景**（例如仅复杂争议策略/重大风险复核用 `u2`，常规 HIGH 节点评估轻量模型）。

## 5. 工程优化建议（本次未改代码，仅记录）

- **大批量种子向量可改批量接口提速**：当前 `rag.embed()` 一次只向 `/embeddings` 传 1 条 `input`（1,234 块串行耗时 ~297s）。硅基流动 `/embeddings` 已实测支持数组批量输入（一次 32 条返回 32 个 1024 维向量全部正常），未来可在 `rag` 增加批量预取向量或种子并行度（控制 429 限流）把全量种子时间压到几十秒级。生产日常增量入库（几条/几十条）当前单条延迟 ~0.1s 已完全够用。
- 本地 `.env` 已更新为 `LLM_EMBED_BASE=https://api.siliconflow.cn/v1`、`LLM_EMBED_MODEL=BAAI/bge-m3` 与该可用 key（文件 `gitignore` 保护，不会入库）；生产服务器 `.env` 与生产知识库重建需在 R1 上线窗口同步配置并复核。
