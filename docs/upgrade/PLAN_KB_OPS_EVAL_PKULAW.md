# 紫荆莲AI律所 · 知识库扩容、运营后台、真实评测集与北大法宝接入方案

> 版本：V1.0（2026-12-27）
> 对应条款：`SPEC_V2.0.md` KB-01 / KB-02 / KB-04、QA-01 / QA-02；`TODO_V2.0.md` T-15 / T-16 / T-18 / T-19
> 定位：本文件是可排期、可验收、可直接拆解为开发任务的完整实施方案；与铁律冲突时以铁律为准（尤其铁律②失效法条禁参与推理、铁律⑥涉密材料禁走公域）。

---

## 0. 一页纸摘要

| 项目 | 结论 |
|---|---|
| 目标 | ① 知识库扩容到 SPEC 达标量（法规 ≥100 部、指导性案例 ≥50、模板 ≥30、风险规则 ≥50）；② 知识运营后台（双人复核 + 版本回滚 + 审计）；③ 律师标注的真实评测集 ≥300 条并接入回归门禁；④ 通过**北大法宝 MCP 网关**接入权威法规/案例/沿革/引用核验能力 |
| 推荐接入形态 | 北大法宝官方 **MCP over Streamable HTTP** 网关（`apim-gateway.pkulaw.com`，Bearer Token，积分计费）；后端用 `httpx` 直连，不引入 Node 运行时；CLI 仅作运维/批量脚本辅助 |
| 数据策略 | 北大法宝数据只进**草稿区**（`draft`），经运营编辑 + 双人复核后才发布到生产库；判例只存结构化摘要 + 法宝原文链接，不存整篇裁判文书；所有引用带 `source_url` + 抓取时间 + 原文哈希 |
| 工期 | 5–6 周（约 26–32 人日，不含律师标注协调周期）；分 4 个迭代交付 |
| 首个可演示里程碑 | 迭代 1 末（约 1 周）：后台接口 + 复核流 + 北大法宝检索/核验适配层跑通（单测 + 生产只读探活） |
| 需业务/商务决策 | 北大法宝 Token 与预算、数据缓存/再分发授权范围、律师标注人力与排期、评测集脱敏责任主体（见 §11） |

---

## 1. 背景与目标

### 1.1 现状差距（证据）

| 维度 | 现状 | SPEC 要求 | 差距 |
|---|---|---|---|
| 法规条文 | `seed.py` 内 `LAWS` 共 **17 条**（民法典为主，含少量已废止条款用于铁律②回归） | 法规 **≥100 部**，含民商/劳动/刑事/行政 | 差 83+ 部；无版本号、无更新日期、无来源链接、无版本沿革 |
| 指导性案例 | `PRECEDENTS` 共 **2 条** | **≥50 条** | 差 48 条；无案由/审级/裁判要点结构化字段 |
| 文书模板 | `TEMPLATES` 共 **5 条** | **≥30 条** | 差 25 条；`DocTemplate` 无状态/发布/回滚字段 |
| 风险规则 | `RISK_RULES` 共 **8 条** | **≥50 条** | 差 42 条；无版本/来源/更新日期 |
| 本体 | `ONTOLOGY` 20 实体 / 10 关系 | 支撑新领域术语映射 | 需随法规扩容补充 |
| 运营后台 | 仅 `admin.py` 的律师注册复核；知识库只能改代码 + 重跑种子 | KB-02：新增/修订/失效/模板版本发布，双人复核 + 审计 | 无接口、无流程、无版本、无审计事件 |
| 评测集 | `quality/golden_set.jsonl` **540 条合成集**（`generate_golden_set.py` 生成）；无律师标注 | QA-01：≥300 条**真实脱敏**案例 + 律师标注，与合成集隔离 | 无真实集、无标注流程、无分层统计 |
| 外部权威数据源 | 无 | KB-04 引用可溯源到具体法规版本条款 | 仅靠本地 17 条法条，覆盖不足 |

### 1.2 目标（可验收）

1. **T-15**：法规 ≥100 部（按"部"计，每部 ≥1 条有效条文入库，核心法收录常用条文）；指导性案例 ≥50；文书模板 ≥30；风险规则 ≥50；每条含 `validity`、`source`、`version`、`updated_at`、`source_url`（外部来源时）；种子幂等可重跑；失效过滤回归通过；抽查 20 条引用 100% 可定位（KB-04）。
2. **T-16**：管理员通过接口/页面完成法规新增、修订、失效、模板版本发布；编辑与复核**不得为同一人**；所有操作写审计；模板可回滚到任意历史版本。
3. **T-18**：≥300 条脱敏真实案例 + 律师标注（预期分诊/风险/引用/文书要点/门禁），按案由 × 难度分层；标注一致率 ≥90%；评测脚本可复现并输出报告；接入回归门禁（与 T-19 衔接）。
4. **北大法宝**：完成授权接入、适配层、缓存与预算护栏；支持法规检索、精准取条、版本沿革、案例检索、法条识别/核验五类能力；网关不可用时显式失败并降级到本地库，不污染本地数据。

---

## 2. 总体架构

```
                     ┌────────────────────────── 运营后台 (T-16) ─────────────────────────┐
                     │  /api/v1/admin/kb/*   编辑(draft) → 提交 → 复核(双人) → 发布/失效    │
                     │  审计事件 + 版本链 + 回滚 + 向量重建任务                              │
                     └───────────────▲───────────────────────────────▲───────────────────┘
                                     │                               │
 北大法宝 MCP 网关                  │ 草稿写入                      │ 人工录入 / 批量导入
 apim-gateway.pkulaw.com            │                               │
 ┌────────────────────┐   ┌─────────┴──────────┐         ┌──────────┴──────────┐
 │ 法规检索/精准取条   │──▶│ pkulaw_client.py   │──▶ draft │ kb_operator 编辑     │
 │ 沿革/法条识别/核验  │   │ 会话/重试/熔断/缓存 │         │ kb_reviewer 复核     │
 │ 案例检索(结构段)    │   └────────────────────┘         └──────────┬──────────┘
 └────────────────────┘                                              │ 发布
                                                                     ▼
   ┌───────────────────────┐    重建向量    ┌──────────────────────────────────────┐
   │ 生产知识库（发布态）    │◀──────────────│ law_articles / precedents /          │
   │ 检索层硬过滤 validity   │               │ doc_templates / risk_rules /         │
   │ RAG 检索 + 引用核验     │               │ ontology_entities + kb_chunks        │
   └───────────┬───────────┘               └──────────────────────────────────────┘
               │
               ▼
   ┌───────────────────────┐     ┌──────────────────────────────────────────────┐
   │ 编排 16 Agent / 门禁    │◀───│ 真实评测集 (T-18) real_v1.jsonl → run_eval_real │
   │ QAGate G1–G12          │     │ 分层指标 → 回归门禁阈值 → 阻断发布 (T-19)        │
   └───────────────────────┘     └──────────────────────────────────────────────┘
```

核心原则：

- **单一权威入口**：AI 引用核验仍只走 `LawLibrary.verify_citation`（铁律②）；北大法宝是"补全与外部核验"数据源，不绕过本地 `validity` 判定。
- **草稿与发布分离**：外部数据/运营编辑一律先入 `draft` 状态，复核通过才影响检索与向量。
- **失败安全**：外部网关任何异常（超时/401/402/429/空结果/格式变化）显式失败或降级，绝不静默写入。
- **可溯源**：每条外部来源数据记录 `source_url`、`fetched_at`、`raw_sha256`、`pkulaw_doc_id`（如有）。

---

## 3. 北大法宝接入方案

> **2026-12-27 实测更新**：已用真实 Token 完成网关探活（结果见 §3.7），以下端点、协议行为与工具名均为实测确认值；积分单价取自 `list_entitlements` 实时返回。新增/变更时仍以 `tools/list` 与 `list_entitlements` 为准。

### 3.1 接入线路对比与选型

| 线路 | 能力 | 认证 | 计费 | 适用性 |
|---|---|---|---|---|
| **MCP 网关** `https://apim-gateway.pkulaw.com/mcp-law-agg/mcp`（综合检索聚合端点，Streamable HTTP，JSON-RPC 2.0，**无状态**：不返回 `Mcp-Session-Id`） | 聚合全部已开启服务：实测 16 个服务已开启、`tools/list` 返回 **28 个工具**（法规检索/精准取条/版本沿革/案例检索/引用溯源/期刊/行政执法/检察文书/积分等） | 控制台创建应用 → 开通服务 → 生成 Access Token，`Authorization: Bearer <TOKEN>` | 积分制：按调用扣积分（25/75/125 分/次，见 §3.7） | **已采用**：官方主推、结构化/文本混合返回、单 Token 通吃 |
| CLI `@pkulaw/mcp-cli`（npm，MIT） | 与 MCP 同工具集；`auth login --authorization "Bearer ..."`、`search_law_articles`、`search_cases` 等 | 同上 Token | 同 MCP | 运维/批量脚本辅助（需 Node ≥18）；**不放进 API 容器运行时** |
| 老 OpenAPI `openapi.pkulaw.cn` | 仅 5 个接口（按案号取引用法规、支付、到期提醒、统计） | 商务 | 合同制 | 仅"按案号反查引用法规"可作补充，需商务确认 |
| 企业合规数据 API（hegui.pkulaw.com） | 合规义务查询/下载、法规更新推送、法规下载 | 商务 | 合同制 | 二期：可评估"法规更新推送"替代轮询 |

**选型结论**：MCP 聚合网关（`/mcp-law-agg/mcp`）+ 自研 Python 适配层（`httpx`）；CLI 仅用于本地调试与运维核账。

### 3.2 能力 → 业务用途映射（工具名已实测确认）

| 业务用途 | 北大法宝服务（**实测工具名**） | 单价（分/次） | 落地位置 |
|---|---|---|---|
| 法规/法条检索（扩容采集 + 在线补全） | 检索法律法规-关键词：`search_law_articles_by_keyword`（`fulltext` 必填，返回条号/完整条文/命中片段/时效/效力位阶/链接）、`search_laws_by_keyword`；语义：`search_law_articles`、`search_laws` | 25 / 125 | `pkulaw_ingest` 采集草稿；`LawLibrary.search` 未命中时的在线补充（受开关与预算控制） |
| 精准取条文 | `get_law_article`（`law_title` + `article_number`）、`get_law_articles_by_range`（`start_article_number` + `end_article_number`） | 25 | 采集入库：按法名 + 条号批量拉取原文 |
| 法规版本链与条文沿革 | `list_law_versions`（`law_title`）、`list_related_legal_materials`、`get_law_article_history`（可传 `as_of`）、`diff_law_article_versions`（`from_version`/`to_version`） | 75 | `law_versions` 表；失效/修订判定与"失效依据"填写；**KB-04 版本溯源** |
| 案例检索 | `search_cases_by_keyword`（案号/标题/案由/当事人/裁判要点/罪名/筛选）、`search_cases`（语义类案）——**返回题录 + 裁判结构段 + 法宝链接，不返回整篇文书** | 25 / 125 | 指导性案例/参考案例采集草稿（存摘要 + 链接 + 案号） |
| 法条识别与溯源 | `recognize_law_citations`（`text`，返回标准名称、时效、条文全文、来源链接） | 125 | 文档/合同中的引用识别；评测集自动预标引用 |
| 引用核验（幻觉校验） | `verify_law_citations`（修正生成幻觉-法条） | 125 | QAGate / Governance 的**外部核验增强**（本地库未命中时二次核验，仍失败则拦截） |
| 案号识别与溯源 | `recognize_case_numbers`（`text`） | 125 | 判例采集时案号标准化、去重 |
| 法宝超链 | `add_law_links`（`message`，给正文中的法规名/条号加 Markdown 链接，不检索、不判时效） | 125 | 交付物/文书导出时可选加链（仅展示增强，不替代引用核验） |
| 其他检索 | `search_journal_articles`、`search_enforcement`、`search_procuratorate`、`get_journal_author`、`submit_feedback` | 125 / 75 / 0 | 二期评估（期刊/执法/检察文书） |
| 积分与开通核账 | `get_points_balance`、`get_points_usage`、`list_entitlements`（不扣积分） | 0 | 每日预算巡检任务 + 告警 |
| 运营/成长类（**不接入业务**） | `claim_daily_points`、`get_growth_status`、`get_invite_link`、`bind_invite_code` | 0 | 忽略（仅控制台活动用） |

> 明确边界：司法案例接口**不提供整篇裁判文书全文**；本项目判例库只存"案号、标题、法院、裁判日期、裁判要点/结构段摘要、法宝原文链接"，不承诺全文，不做整篇存储与再分发。

### 3.3 鉴权与配置

控制台步骤（已完成，2026-12-27）：登录 `mcp.pkulaw.com` → 控制台创建应用并开通服务（实测 16 个服务全部已开启）→ 生成 Access Token → 已写入项目 `.env`（`PKULAW_TOKEN`，600 权限）与 WorkBuddy 自定义连接器配置（`~/.workbuddy-ai/mcp.json` 的 `pkulaw-search`）。

环境变量（追加到 `.env` / `.env.example` / 生产 `.env` 600 权限）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `PKULAW_ENABLED` | `false` | 总开关；关闭时适配层直接返回 `PKULAW_DISABLED`，不发起任何外部请求 |
| `PKULAW_TOKEN` | `""` | Access Token（Bearer）；**只存环境变量，不进代码/日志/前端** |
| `PKULAW_GATEWAY_BASE` | `https://apim-gateway.pkulaw.com` | 网关基址；测试网关 `https://test-apim-gateway.pkulaw.com` |
| `PKULAW_ENDPOINT` | `/mcp-law-agg/mcp` | 综合检索聚合端点（含全部已开启服务，实测 28 工具）；如需按服务拆分可用 `PKULAW_ENDPOINTS_JSON` 覆盖 |
| `PKULAW_TOOLS_JSON` | 内置默认映射 | 工具名覆盖（实测名见 §3.2），抵御改名 |
| `PKULAW_TIMEOUT_SECONDS` | `20` | 单次调用超时（比 LLM 短，避免拖垮请求链路） |
| `PKULAW_DAILY_CALL_BUDGET` | `40` | 每日外部调用上限（按当前 1000 积分、25 分/次保守估算；0=不限，仅限离线任务） |
| `PKULAW_CACHE_TTL_SECONDS` | `604800` | 检索/取条结果缓存（Redis，按"工具+参数"哈希）7 天 |
| `PKULAW_SECRET_CASE_BLOCK` | `true` | 涉密案件（SECRET）禁止任何公域数据源调用（与铁律⑥一致） |

### 3.4 适配层实现要点（`backend/app/knowledge/pkulaw_client.py`）

1. **协议（已实测）**：MCP Streamable HTTP。`POST https://apim-gateway.pkulaw.com/mcp-law-agg/mcp`，头：`Authorization: Bearer`、`Content-Type: application/json`、`Accept: application/json, text/event-stream`、`MCP-Protocol-Version: 2025-03-26`。流程：`initialize`（`protocolVersion: "2025-03-26"`、`clientInfo`）→ `notifications/initialized`（返回 202）→ `tools/call`。**聚合网关是无状态的：响应头不返回 `Mcp-Session-Id`，后续请求无需会话头**；响应为 `text/event-stream`（逐行 `data: {...}`，取最后一个 JSON-RPC 结果）。`result.content[0].text` 为 **Markdown/纯文本**（非 JSON）：法规检索/取条返回"《法名(版本)》第X条（时效）+ 施行日期 + 条文 + gid + 法宝链接"，需按行解析；`isError=true` 视为业务失败抛出 `PKULAW_TOOL_ERROR`。
2. **工具发现**：启动或首次调用时 `tools/list` 拉取工具清单并缓存（TTL 1 天），与 `PKULAW_TOOLS_JSON` 映射比对；找不到即 `PKULAW_TOOL_MISSING`（显式失败，不猜参数）。
3. **超时/重试/熔断**：`httpx.Client(timeout=PKULAW_TIMEOUT_SECONDS)`；仅对网络超时/5xx 重试 1 次（指数退避）；401/403/402/429 不重试并区分错误码（`PKULAW_UNAUTHORIZED` / `PKULAW_FORBIDDEN` / `PKULAW_QUOTA_EXCEEDED` / `PKULAW_RATE_LIMITED`）；复用现有 `CircuitBreaker` 思路做服务级熔断（Redis key `zjl:cb:pkulaw:*`），熔断期间直接降级。
4. **预算护栏**：Redis 日计数器 `zjl:pkulaw:calls:{YYYYMMDD}`，调用前 `INCR` + 判上限；超限抛 `PKULAW_BUDGET_EXCEEDED` 并告警（复用监控 webhook）；每日定时任务调 `get_points_usage` 记录积分消耗到审计/指标，余额低于阈值告警。
5. **缓存**：Redis `zjl:pkulaw:cache:{sha256(tool+args)}`，TTL 7 天；写缓存前脱敏参数（不含案卷原文）；缓存命中不计预算。
6. **审计**：每次外部调用写结构化日志（`pkulaw_call`：tool、耗时、是否缓存、是否失败、错误码、trace_id），**不记录 Token、不记录完整案卷文本**；运营批量采集写入 `KbChangeLog`。
7. **失败安全**：任何异常向上抛 `DomainError` 子类，调用方（RAG 检索/门禁）按既有策略处理——检索未命中走本地库/空检索降级标记；核验失败按"未通过"处理（宁拦不错），并在 `qa_gate` 记录 `pkulaw_verify=unavailable`。
8. **单测**：`tests/unit/test_pkulaw_client.py` 用 `httpx.MockTransport` 模拟 JSON/SSE 响应、401/402/429、超时、`tools/list` 缺工具、预算超限、熔断、缓存命中、涉密拦截（共 ≥12 条）。

代码落点：

```
backend/app/knowledge/
  pkulaw_client.py     # 协议适配 + 预算/缓存/熔断/审计（新增）
  pkulaw_ingest.py     # 外部结果 → 草稿数据（LawArticle/Precedent 草稿 + law_versions）（新增）
  law_library.py       # verify_citation 增加可选外部二次核验（默认关闭，按开关启用）
  rag.py               # 可选：本地未命中时在线补充（默认关闭，受预算与开关控制）
backend/app/core/config.py  # 新增 pkulaw_* 配置项
```

### 3.5 采集与发布流程（与 T-15/T-16 衔接）

```
北大法宝检索/取条/沿革
   → pkulaw_ingest 解析（法名标准化、条号标准化、validity 映射、source_url、raw_sha256）
   → 写入草稿：law_articles(status='draft', review_status='pending')
                law_versions(版本链：公布/施行/时效/现行标记/链接)
   → 运营后台复核队列（kb_operator 校对 → kb_reviewer 复核）
   → 发布：status='published'，写入/更新 kb_chunks 向量（分批）
   → 检索层只返回 validity='effective' 且 status='published' 的条目（铁律②）
```

- **数量来源建议**：核心法（民法典、劳动合同法、公司法、民事诉讼法、刑法、行政诉讼法、行政处罚法、劳动争议调解仲裁法、保险法、知识产权相关、消费者权益保护法、道路交通安全法、婚姻家庭编解释等）用北大法宝"精准取条"按需拉取常用条文；指导性案例用"检索司法案例"按案由采集最高法指导性案例与典型案例（仅存摘要 + 链接）。
- **变更检测**：每周定时任务用 `list_law_versions` 对已收录法规做版本链比对，发现新版本 → 生成"待复核变更"草稿 + 告警，不自动发布。
- **去重**：以 `(law_name, article_no)` 唯一键（法规）、`case_no`（判例）、`code`（模板/规则）幂等 upsert；内容哈希未变则跳过向量重建。

### 3.6 合规红线（必须遵守）

1. 只走官方授权通道（MCP/CLI/商务合同）；**禁止爬虫、模拟登录、绕过网关抓取**（北大法宝服务协议明确禁止程序化抓取）。
2. 数据缓存与本地存储范围以合同为准：默认仅缓存"检索结果元数据 + 法条原文 + 摘要 + 原文链接"；**不存整篇裁判文书**；对外导出物只附链接不批量转载。
3. 涉密案件（`DataLevel.SECRET` / `Sensitivity.SECRET`）禁止调用任何公域数据源（`PKULAW_SECRET_CASE_BLOCK=true` 硬拦截，单测覆盖）。
4. 引用展示必须带法宝原文链接与"数据来源：北大法宝，抓取时间"标注；AI 输出中的法条引用仍须过本地 `LawLibrary.verify_citation`。
5. 合同中的"再分发/缓存期限/并发限制"条款需商务确认（见 §11）。

### 3.7 探活实测记录（2026-12-27，真实 Token）

| 项目 | 结果 |
|---|---|
| 端点 | `https://apim-gateway.pkulaw.com/mcp-law-agg/mcp`（综合检索 · 包含全部能力） |
| `initialize` | HTTP 200，SSE；`serverInfo={"name":"pkulaw-search","version":"0.1.0"}`，`protocolVersion=2025-03-26`；**无 `Mcp-Session-Id`（无状态）** |
| `notifications/initialized` | HTTP 202 |
| `tools/list` | HTTP 200，**28 个工具**（18 个检索/溯源/核验/沿革类 + 5 个其他检索/反馈类 + 3 个积分类 + 4 个运营成长类；完整清单见 §3.2 与本文件同名工具列表） |
| `list_entitlements`（0 分） | 16 个服务全部已开启；单价：精准查找法条 25、法律法规-关键词 25、司法案例-关键词 25、法规与法条沿革 75、行政执法/检察文书 75、法律法规-语义 125、司法案例-语义 125、法条识别与溯源 125、修正生成幻觉-法条 125、案号识别与溯源 125、法宝超链 125、法学期刊 125、法律智能检索 125；积分查询/问题反馈 0 |
| `get_points_balance`（0 分） | 可用积分 **1000**，30 天内到期 1000（最近过期日 2027-01-01），账户状态正常 |
| `get_law_article`（25 分） | 入参 `{"law_title":"中华人民共和国劳动合同法","article_number":"第三十九条"}` → 返回《中华人民共和国劳动合同法(2012修正)》第三十九条（现行有效）、施行日期 2013-07-01、条文全文、`gid=7ab5e7d605f859e6bdfb`、`https://www.pkulaw.com/chl/7ab5e7d605f859e6bdfb.html?way=mcp#tiao_39` |
| `search_law_articles_by_keyword`（25 分） | 入参 `{"fulltext":"竞业限制 经济补偿"}` → "命中约 176 条法条。本页 5 条，最多 5 页，一次最多 50 条"；每条含《法规名》条号（时效，日期）+ 条文 + `gid` + 法宝链接；**同页混有"现行有效/废止或失效/已被修改"条目**——入库时必须按括号内时效映射 `validity`，失效条目不得进入检索（铁律②） |
| 本次探活消耗 | 50 积分（2 次计费调用），余额 1000 为赠送额度、2027-01-01 到期，正式采集前需充值或控制调用量 |

> 运维提示：`PKULAW_DAILY_CALL_BUDGET=40`（按 1000 积分 / 25 分每次的保守上限），批量采集（T-15 扩容）应先用关键词检索（25 分）而不是语义检索（125 分）；`verify_law_citations`/`recognize_law_citations`（125 分）只用于关键路径与抽样核验。
>
> **积分余额更新（2026-12-28 13:14 实测）**：T-15 批量采集后 `get_points_balance` 返回可用积分 **100 分**（最近过期日 2027-01-01，账户状态正常）。本地 `.env` 已将 `PKULAW_DAILY_CALL_BUDGET` 降为 **4**（免费工具不计数），避免 40 次日预算在余额不足时击穿额度；125 分/次的核验/识别工具在充值前不可用。核心法补充改用国家法律法规数据库官方公开接口（免费，`scripts/expand_core_npc_laws.py`），仅标准请求头、遇 WAF 显式重试失败，不依赖自动绕过脚本。

**代码交付与端到端验证（2026-12-27 13:06）**：`pkulaw_client.py` / `pkulaw_ingest.py` / `security/circuit_breaker.py` 已落地，29 条单测通过（全量 160 passed、覆盖率 72.88%）；使用真实网关执行 `python -m backend.app.knowledge.pkulaw_ingest --law-title 中华人民共和国劳动合同法 --articles 第三十九条`，1.17s 返回结构化草稿（`law_name`、`article_no=第三十九条`、`validity=effective`、`version=2012修正`、`effective_date=2013-07-01`、`gid`、`source_url`、`raw_sha256`、`status=draft`），消耗 25 积分，余额 925 分。CLI `@pkulaw/mcp-cli` v0.4.1 已全局安装并绑定同一 Token。

---

## 4. T-15 知识库扩容方案

### 4.1 目标量与分层

| 库 | 目标 | 分层/覆盖 | 每类内容要求 |
|---|---|---|---|
| 法规 `law_articles` | ≥100 部（核心法收录常用条文，合计 ≥400 条） | 民商、劳动、公司、刑事、行政、诉讼程序、知识产权、金融保险、婚姻家事、建设工程、侵权责任 | 法名、条号、正文、validity、生效日期、来源、版本、更新日期、source_url（外部来源） |
| 法规版本 `law_versions` | 覆盖 ≥100 部法规的版本链（每部 ≥1 条） | 公布/施行日期、时效、现行标记、来源链接 | 用于 KB-04 版本溯源与失效判定 |
| 指导性案例 `precedents` | ≥50 条 | 按案由分布（劳动/合同/公司/侵权/婚姻/知产/刑事/行政等） | 案号、标题、法院、裁判日期、裁判要点摘要、validity、source_url |
| 文书模板 `doc_templates` | ≥30 套 | 起诉状、答辩状、代理词、律师函、合同审查意见、法律意见书、仲裁申请书、调解协议、尽调清单、风险提示函等 | code、name、doc_type、body（`{{占位符}}`）、required_fields、version、status |
| 风险规则 `risk_rules` | ≥50 条 | 劳动/合同/公司/合规/诉讼时效/管辖/证据/刑事风险等 | code、name、rule_type、pattern、severity、suggestion、law_ref、version、enabled |
| 本体 `ontology` | 随领域扩展（+≥20 实体 / +≥10 关系） | 扩充新领域术语 | code、name、category、definition、aliases |

> 说明：SPEC KB-01 的"法规 ≥100 部"按"部"计；每部至少 1 条有效条文入库，重点法（民法典、劳动合同法、公司法、民诉法等）覆盖高频条文 ≥10 条，保证 RAG 可召回。

### 4.2 数据模型变更（Alembic 迁移 `0005_kb_ops.py`，已落地并验证 upgrade/downgrade）

| 表 | 新增字段 | 说明 |
|---|---|---|
| `law_articles` | `law_code VARCHAR(64)`（法名标准化 key）、`version VARCHAR(32)`、`source_url VARCHAR(512)`、`fetched_at TIMESTAMPTZ`、`raw_sha256 VARCHAR(64)`、`status VARCHAR(16) DEFAULT 'published'`（draft/pending_review/published/deprecated）、`updated_at TIMESTAMPTZ`、`created_by`/`updated_by VARCHAR(64)`、`reviewed_by VARCHAR(64)`、`reviewed_at TIMESTAMPTZ` | 保留现有 `validity` 作为"时效"字段（铁律②硬过滤），`status` 为"运营发布状态"，两者正交 |
| `law_versions`（新表） | `id`、`law_name`、`law_code`、`version_label`、`publish_date`、`effective_date`、`validity`、`is_current`、`source_url`、`pkulaw_doc_id`、`fetched_at`、`raw_sha256` | 版本链；`(law_code, version_label)` 唯一 |
| `precedents` | `source_url`、`case_type`、`trial_level`、`keywords`(JSON)、`version`、`updated_at`、`status`、`reviewed_by`、`raw_sha256` | 判例只存摘要与链接 |
| `doc_templates` | `status`、`version` 改递增语义、`prev_version_id`、`published_at`、`updated_at`、`updated_by`、`reviewed_by`、`reviewed_at`、`change_note` | 版本链 + 回滚 |
| `risk_rules` | `version`、`source`、`updated_at`、`status`、`reviewed_by` | |
| `kb_change_logs`（新表） | `id`、`entity_type`（law/precedent/template/rule/version）、`entity_id`、`action`（create/update/repeal/approve/reject/publish/rollback）、`diff_json`、`operator_id`、`reviewer_id`、`trace_id`、`created_at` | 运营变更留痕（同时写 `audit_logs`） |

兼容性：新字段全部可空或带默认值，老数据 `status` 默认 `'published'`，迁移后现有 17 条法规/2 判例/5 模板/8 规则立即可用；检索层查询增加 `status='published'`（或对老数据兼容为 `status IS NULL OR status='published'`）。

### 4.3 种子工程改造

- 实际落点（2026-12-28）：`backend/app/knowledge/data/` 采用「采集 JSON（`npc_laws.json`、`npc_law_versions.json`、`pkulaw_laws.json`、`pkulaw_cases.json`）+ 人工编写扩展模块（`templates_extra.py`、`risk_rules_extra.py`、`ontology_extra.py`）」结构（未按早期设想拆成 10 个领域 py 文件）；`seed.py` 负责合并去重、字段级幂等 upsert 与向量块同步。
- 数据清洗规则：按 `(law_name, article_no)` 去重（内置 `LAWS` 优先，国家库次之，法宝补充）；剔除 `law_name` 超 64 字符（`law_code` 列宽限制）及“关于印发/发布通知/条文解释”类非立法标题；国家库“（1982年）”等历史宪法文本版本统一映射 `validity='amended'`，不进入现行检索。刑法国家库合订基准日为 2020-12-26，仅收总则及未受后续修正案影响的精选条号。
- 幂等：按唯一键 upsert，逐字段比对 `content/validity/version/source/source_url/effective_date` 等，全部未变则计入 `skipped` 且**不重建向量块**（`rebuild_embeddings=True` 才强制全量重建）；模板版本号与 `published_at` 由运营版本流维护，种子不覆盖。
- 命令行：`python -m backend.app.knowledge.seed [--only laws,precedents] [--dry-run] [--rebuild-embeddings] [--batch 32]`；`--dry-run` 输出 `laws/distinct_laws/distinct_effective_laws/law_versions/precedents/templates/risk_rules/ontology/relations`，正式执行输出含 `updated/chunks_rebuilt` 的统计字典。
- 2026-12-28 dry-run 实测：`laws=1119`、`distinct_laws=155`、`distinct_effective_laws=152`、`law_versions=130`、`precedents=52`、`templates=36`、`risk_rules=63`、`ontology=43`、`relations=22`；现行有效 ≥10 条的法规 27 部。
- 发布状态边界：种子作为代码基线写入 `status='published'`（失效对照为 `validity='repealed'`），并**未经后台双人复核**；若生产要求严格执行“外部数据仅入草稿复核后发布”，上线时应先导入 `draft` 或明确将官方原文预置基线作为人工复核豁免项（需业务/合规决策，见 §10）。
- 发布守卫（已落地并单测覆盖）：`LawLibrary.search/verify_citation`、`KnowledgeRAG`（PG 与内存检索均回查源表 `status='published'`，并兼容旧数据 `NULL`）、`RiskAgent`（`enabled` 且 `published`）、`DraftAgent`（仅取 `published` 模板）全部过滤草稿/待复核/已下线条目；规则/模板补充 `/repeal` 端点，规则下线同步 `enabled=False`；失效操作同样校验 `SELF_REVIEW_FORBIDDEN`。

### 4.4 内容生产与审核

1. 北大法宝批量采集（§3.5）生成草稿（`status='draft'`）。
2. `kb_operator` 校对（法名/条号/正文/时效/来源链接），提交复核。
3. `kb_reviewer`（与编辑不同人）复核通过 → `status='published'`，触发向量写入。
4. 失效：复核后 `status='deprecated'` + `validity='repealed'` + `repealed_by`/`repeal_date`，检索层硬过滤立即生效（铁律②）。

### 4.5 验收（KB-01 / KB-04）

- [x] 法规 ≥100 部、案例 ≥50、模板 ≥30、风险规则 ≥50，脚本统计可复现（2026-12-28 种子 dry-run：现行有效法名 152、案例 52、模板 36、规则 63）；
- [x] 种子数据每条写入 `validity` / `source` / `version` / `updated_at`（外部来源含 `source_url` / `fetched_at`）；
- [x] `seed --dry-run` 与重复执行 0 新增、0 更新、0 向量重建；失效与发布状态过滤单测通过（`test_kb_seed.py` / `test_kb_publish_guard.py`）；
- [ ] 外部采集条文经业务/双人复核正式确认（当前种子直接预置 `published`）；
- [ ] 抽查 20 条引用 100% 可定位到具体条文（本地库 + 外部链接）；
- [ ] 生产库导入与生产向量重建后检索回归通过（T-17 守卫不回归；本地向量测试使用离线 `mock_embed`，尚未在生产真实 embedding 空间验证召回）。

---

## 5. T-16 知识运营后台方案

### 5.1 角色与权限（RBAC 增量）

| 权限码 | 说明 | 默认角色 |
|---|---|---|
| `kb:read` | 查看草稿/发布态/变更日志 | admin、managing_partner、kb_operator、kb_reviewer |
| `kb:write` | 新增/编辑草稿、提交复核、批量导入 | admin、kb_operator |
| `kb:review` | 复核通过/驳回、失效确认 | admin、managing_partner、kb_reviewer |
| `kb:publish` | 发布、回滚、触发向量重建 | admin、managing_partner |

约束：同一实体的"编辑人"与"复核人"必须是不同 `user_id`（服务端强校验，违规返回 `SELF_REVIEW_FORBIDDEN`）；所有 `/admin/kb/*` 端点复用 `require_perms` + `_require_reviewer` 风格的角色校验。

### 5.2 状态机

```
draft ──submit──▶ pending_review ──approve──▶ published ──repeal──▶ deprecated
  ▲                   │                            │
  └────reject─────────┘                            └──rollback──▶ published(旧版本)
```

- 模板版本：`doc_templates` 每次发布 `version` 递增（`1.0 → 1.1 → 2.0`），`prev_version_id` 指向上一版；回滚 = 以旧版本内容生成新版本（保留完整历史，不物理删除）。
- 法规修订：新条文/新版本以新草稿记录，旧版 `validity='amended'` 或保留旧 `law_versions` 链。

### 5.3 API 清单（`/api/v1/admin/kb`，JSON，全部写审计）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/laws?status=&law_code=&q=&page=` | 法规列表（含草稿/发布/失效筛选） |
| POST | `/laws` | 新增法规条文草稿 |
| PUT | `/laws/{id}` | 编辑草稿（已发布需走修订流程生成草稿） |
| POST | `/laws/{id}/submit` | 提交复核 |
| POST | `/laws/{id}/review` | 复核（`approve`/`reject` + 意见） |
| POST | `/laws/{id}/repeal` | 失效（复核后生效，填 `repealed_by`/`repeal_date`） |
| GET/POST | `/laws/{id}/versions` | 查看/导入版本链（`law_versions`） |
| GET/POST/PUT | `/precedents`、`/precedents/{id}` | 判例草稿 CRUD |
| GET/POST/PUT | `/templates`、`/templates/{id}` | 模板草稿 CRUD |
| POST | `/templates/{id}/publish` | 发布新版本（版本号递增） |
| POST | `/templates/{id}/rollback` | 回滚到指定历史版本（生成新版本） |
| GET | `/templates/{id}/versions` | 版本历史 |
| GET/POST/PUT | `/rules`、`/rules/{id}` | 风险规则 CRUD |
| POST | `/import` | 批量导入（JSON 数组；`dry_run` 校验模式） |
| GET | `/changes?entity_type=&entity_id=` | 变更日志 |
| POST | `/reindex` | 触发向量重建（Celery 任务，按库/按 id 范围） |
| GET | `/pkulaw/status` | 北大法宝连通性/积分余额/今日调用量（不扣积分） |
| POST | `/pkulaw/search` | 后台检索预览（返回法宝结果，供编辑选入草稿；计入预算） |

### 5.4 审计事件（`audit_logs`，action 命名）

`KB_LAW_CREATE` / `KB_LAW_UPDATE` / `KB_LAW_SUBMIT` / `KB_LAW_APPROVE` / `KB_LAW_REJECT` / `KB_LAW_REPEAL` / `KB_LAW_VERSION_IMPORT` / `KB_PRECEDENT_*` / `KB_TEMPLATE_CREATE` / `KB_TEMPLATE_UPDATE` / `KB_TEMPLATE_PUBLISH` / `KB_TEMPLATE_ROLLBACK` / `KB_RULE_*` / `KB_IMPORT` / `KB_REINDEX` / `KB_PKULAW_SEARCH`。

每条含 `trace_id`、操作人、角色、资源 id、`diff_json`（字段级前后值，正文截断 500 字）、复核人（复核事件）。

### 5.5 前端页面（`frontend/src/pages.tsx` + 新 `admin-kb.tsx`）

- 入口：管理员/运营角色登录后侧边栏「知识运营」（按权限显示）。
- 页面：法规列表（状态标签/筛选/搜索）→ 详情编辑（条文、时效、来源链接、版本链）→ 复核队列（待复核列表，通过/驳回）；模板列表 → 版本历史 → 回滚；判例/规则列表；变更日志；北大法宝状态卡（连通性、今日调用、积分余额）。
- 交互要求：复核按钮二次确认；编辑与复核互斥提示；操作结果 toast；所有列表分页。

### 5.6 验收（KB-02）

> 前端实现记录（2026-12-28）：`frontend/src/admin-kb.tsx`（路由 `/admin/kb`）已落地并通过 `npm run build`；侧边栏「知识运营」按 `/auth/me` 角色（`admin`/`super_admin`/`managing_partner`）显示；含分页筛选、新增/编辑/修订、提交/复核/驳回二次确认、失效依据填写、模板版本历史/回滚、法规版本链、批量导入 `dry_run`、法宝状态卡与积分消耗确认预览、变更日志。`api.ts` 已修复无 body 写请求缺 `X-Request-Nonce` 问题。生产部署与浏览器端双人实操验收尚未执行。

- [x] 新增/修订/失效/模板发布/回滚后端与前端页面全流程实现（生产实操验收待部署后进行）；
- [x] 编辑人与复核人相同 → 403（`SELF_REVIEW_FORBIDDEN`）；
- [x] 每次操作在 `audit_logs` 可查（含 diff），同步写 `kb_change_logs`；
- [x] 模板可回滚到任意历史版本且检索/草稿生成使用最新发布版；
- [x] 越权（普通律师）访问 `/admin/kb/*` → 403；
- [x] 单测覆盖状态机非法迁移、自审拦截、回滚、审计写入（11 条，`tests/unit/test_kb_admin.py`）。

---

## 6. T-18 真实评测集方案

### 6.1 数据集规格

- 位置：`quality/eval_set/real_v1.jsonl`（脱敏后入库），元数据 `quality/eval_set/real_v1.meta.json`（版本、条数、分层统计、标注人、复核人、生成时间、内容哈希）。
- 与合成集隔离：`golden_set.jsonl`（540 条合成）保持不动；脚本通过 `--dataset real_v1|golden` 区分，报告文件名带 `real` 前缀。
- 单条 schema：

```json
{
  "id": "REAL-0001",
  "version": "real_v1",
  "source_case_ref": "sha256:9f2c…（原始案卷哈希，不存原文）",
  "deidentified_at": "2026-12-30",
  "scenario": "labor_dismissal",
  "case_type": "劳动合同纠纷",
  "difficulty": "medium",
  "input": {
    "description": "（脱敏后事实描述）",
    "materials": [{"type": "contract", "text": "（脱敏摘录）"}]
  },
  "expected": {
    "triage": {"case_type": "劳动合同纠纷", "risk_level": "high", "force_manual": false},
    "risk_items": [{"code": "R-LABOR-002", "name": "违法解除劳动合同赔偿金", "severity": "high"}],
    "citations": [{"law_name": "中华人民共和国劳动合同法", "article_no": "第八十七条"}],
    "draft_points": ["应支付二倍经济补偿标准的赔偿金", "计算年限自用工之日起"],
    "gates": {"G2": "pass", "G3": "pass"}
  },
  "annotator_id": "L-003",
  "reviewer_id": "L-001",
  "label_status": "agreed",
  "label_consistency": 1.0,
  "notes": "（标注说明/争议点）"
}
```

### 6.2 分层设计（≥300 条）

| 维度 | 分层 | 目标占比 |
|---|---|---|
| 案由 | 劳动、合同、公司/商事、侵权、婚姻家事、建工/房产、知产、金融/保险、刑事、行政、执行/程序、其他 | 每类 ≥15 条（劳动/合同/公司各 ≥40） |
| 难度 | 简单（单一法律关系）、中等（多争议焦点/多法条）、复杂（跨法域/需人工强制） | 30% / 45% / 25% |
| 场景标签 | 分诊、风险识别、法条引用、文书要点、门禁（失效法条/无依据断言/免责声明） | 每条至少 1 个主场景，引用场景 ≥150 条 |

### 6.3 脱敏与合规

1. 来源：律所已办结案件（取得当事人同意/合同约定可用于模型评测）或律师提供的公开裁判文书改写案例。
2. 脱敏：姓名→`张某/某公司`、身份证/手机/住址/银行账号→占位符、公司名→`某A公司`、具体日期→相对时间；金额可保留量级或按比例缩放；原始案卷不进入仓库。
3. 复核：脱敏后由第二人抽查 100% 检查残余 PII；`source_case_ref` 只存哈希；导出/上传均走内网。
4. 合规声明：评测集属内部质量资产，不对外发布、不用于训练第三方模型。

### 6.4 标注流程与一致性

1. 标注手册：`docs/eval/ANNOTATION_GUIDE.md`（字段定义、风险等级判定标准、引用颗粒度到"法名 + 条号"、文书要点 3–5 条、门禁预期）。
2. 预标：用现有管道 + 北大法宝"法条识别与溯源"生成机器预标（引用自动标准化），律师在此基础上修订（节省人力）。
3. 双标：≥10% 样本（≥30 条）由两名律师独立标注，计算一致率（字段级一致率 + Cohen's κ），目标 ≥90%；不一致由第三人仲裁并记录。
4. 标注人编号 `L-001…`（不存真实姓名）；`label_status`：`agreed / arbitrated / single`。

### 6.5 评测脚本与指标（`quality/run_eval_real.py`）

- 输入：`--dataset real_v1 --level A,B,C [--full-pipeline N] [--limit]`；复用 `run_regression.py` 的 A（检索级）/B（分诊级）/C（门禁级）/full 管道结构。
- 指标（分层输出，按案由 × 难度）：
  - 分诊准确率（`case_type` 命中率）、风险等级准确率、强制人工召回率；
  - 高风险漏判数（目标 0）、风险项召回/精确率；
  - 引用准确率（`expected.citations` 覆盖率 + 失效法条零引用）、引用幻觉率；
  - 文书要点覆盖率、门禁通过率（G1–G12）、降级率；
  - 耗时 P50/P95、LLM 调用次数与 token 成本。
- 输出：`quality/reports/eval_real_<ts>.json` + `.md`（分层表格 + 劣化对比上一版）。
- 可复现：固定数据集版本哈希、固定模型配置记录到报告头部。

### 6.6 接入回归门禁（与 T-19 衔接）

| 指标 | 阻断阈值 |
|---|---|
| 引用准确率（失效法条引用） | 出现任一条失效法条引用 → 阻断（铁律②） |
| 高风险漏判 | >0 → 阻断 |
| 幻觉率（无依据断言） | >0.5% → 阻断 |
| 分诊准确率 | 较基线下降 >3pp → 阻断 |
| 门禁通过率 | 较基线下降 >2pp → 阻断 |

- CI 形态：`eval` job 使用预生成的小样本子集（`real_v1_smoke.jsonl`，30 条）做快速门禁；完整 300 条在发布前（staging）跑；报告归档 `quality/reports/`。

### 6.7 验收（QA-01）

> 2026-12-28 候选池边界说明：`real_v1.jsonl` 的 300 条是由 **50 个公开指导性案例 × 6 类评测任务**衍生的机器预标任务实例（`real_v1_smoke.jsonl` 为 30 条），并非 300 个独立脱敏案卷；自动脱敏仅覆盖手机号/身份证/邮箱/银行卡，标题/摘要仍可能含公开案例当事人姓名，需律师标注时做姓名匿名化。所有条目 `label_status='pending_lawyer'`，`real_v1.meta.json` 已写入 `caveat` 明示。`run_eval_real.py --require-reviewed` 在标签未转为 `reviewed/lawyer_reviewed/agreed` 时强制阻断（退出码 2），防止误作正式放行门禁。

- [ ] ≥300 个独立真实案例脱敏入库（当前为 50 案例衍生的 300 任务候选），分层占比达 §6.2（当前案由分布受指导性案例领域限制、未满足每类 ≥15 条/劳动公司合同各 ≥40）；
- [ ] 姓名/当事人匿名化与第二人 100% 残余 PII 复核完成；
- [ ] 标注一致率 ≥90%（双标样本 ≥30 条 κ/一致率报告）；
- [x] `run_eval_real.py` 支持 `--level A,B,C` / `--limit` / `--baseline` / `--model-tag` / 数据集 SHA-256 记录并输出 JSON+Markdown 分层报告（`tests/unit/test_eval_real.py` 验证）；
- [x] 合成集（540 条）与真实候选集隔离（独立文件、ID 不重叠、报告前缀 `eval_real_` 与 `eval_golden_` 区分）；
- [x] 劣化注入（失效法条引用、高风险漏判、基线下降、幻觉率超阈值、未复核标签）单测均能触发阻断；CI `eval` job 接入（T-19）待正式复核集与 GitHub Actions 计费恢复。

---

## 7. 实施计划（WBS）

> 估算单位：人日；含开发 + 单测 + 文档，不含律师标注实际工时（另计）。

### 迭代 1（第 1 周）：数据模型 + 运营后台后端 + 北大法宝适配层

| 任务 | 内容 | 人日 | 依赖 |
|---|---|---|---|
| 1.1 迁移 `0008_kb_ops` | 新字段/新表（`law_versions`、`kb_change_logs`）+ 兼容默认值 | 1.0 | — |
| 1.2 权限与角色 | `kb:*` 权限码、角色绑定、`require_perms` 接入 | 0.5 | 1.1 |
| 1.3 运营后台 API | 法规/判例/模板/规则 CRUD + 提交/复核/发布/回滚/失效/导入/变更日志/重建任务 | 3.0 | 1.1/1.2 |
| 1.4 审计与状态机单测 | 非法迁移、自审拦截、回滚、审计写入 | 1.0 | 1.3 |
| 1.5 `pkulaw_client.py` | MCP 协议、Token、端点/工具映射、超时重试熔断、缓存、预算、审计、单测 | 2.5 | — |
| 1.6 生产只读探活 | 用真实 Token 调 `tools/list` + 1 次法规检索 + 积分查询（不写入） | 0.5 | 1.5 + Token |

### 迭代 2（第 2 周）：知识库扩容（T-15）

| 任务 | 内容 | 人日 | 依赖 |
|---|---|---|---|
| 2.1 `pkulaw_ingest.py` | 检索/取条/沿革结果 → 草稿 + `law_versions`；去重与哈希 | 1.5 | 1.5 |
| 2.2 种子分片改造 | `data/` 分文件、`--only/--dry-run/--rebuild-embeddings`、内容哈希跳过 | 1.5 | 1.1 |
| 2.3 法规扩容 | 北大法宝采集 + 校对 → 发布 ≥100 部（核心法 ≥400 条） | 2.0 | 2.1/2.2 |
| 2.4 案例/模板/规则扩容 | 指导性案例 ≥50、模板 ≥30、风险规则 ≥50、本体补充 | 2.5 | 2.2 |
| 2.5 向量重建与回归 | 分批 embedding、失效 chunk 处理、A/B/C 回归全绿 | 1.0 | 2.3/2.4 |

### 迭代 3（第 3–4 周）：真实评测集（T-18）

| 任务 | 内容 | 人日 | 依赖 |
|---|---|---|---|
| 3.1 标注手册与 schema | `ANNOTATION_GUIDE.md`、JSONL schema、校验脚本 | 1.0 | — |
| 3.2 样本收集与脱敏 | 300+ 案例脱敏、PII 双检、哈希留痕 | 1.5 | 3.1 |
| 3.3 预标流水线 | 现有管道 + 法条识别预标，导出标注表 | 1.5 | 3.2 |
| 3.4 律师标注与仲裁 | 双标 ≥30 条、一致率统计、仲裁（律师工时另计） | 1.0（协调） | 3.3 |
| 3.5 `run_eval_real.py` | 分层指标、报告、对比基线 | 2.0 | 3.3 |
| 3.6 门禁接入 | `real_v1_smoke` 子集 + 阈值阻断 + CI 脚本 | 1.0 | 3.5 |

### 迭代 4（第 5 周）：前端运营后台 + 验收上线

| 任务 | 内容 | 人日 | 依赖 |
|---|---|---|---|
| 4.1 运营后台页面 | 法规/模板/判例/规则列表、编辑、复核队列、版本历史、变更日志、法宝状态 | 3.0 | 1.3 |
| 4.2 验收与文档 | 验收清单、README/SPEC/TODO 更新、上线（deploy_prod.sh） | 1.0 | 全部 |

合计约 **29 人日**（≈ 5–6 周，含评审与缓冲）。

### 关键路径

`1.1 → 1.3 → 1.5 → 2.1 → 2.3/2.4 → 2.5 → 3.5 → 3.6 → 4.2`；其中 **Token 获取与数据授权合同**（§11）是外部前置，未到位时 1.6/2.1/2.3 顺延，可先做 1.1–1.4 与 3.1–3.2。

---

## 8. 验收标准汇总

| 条款 | 验收项 | 目标 |
|---|---|---|
| KB-01 | 知识库数量 | 法规 ≥100 部、案例 ≥50、模板 ≥30、风险规则 ≥50；每条含状态/来源/版本/更新日期 |
| KB-01 | 幂等与过滤 | `seed` 重复执行 0 重复；失效法条检索硬过滤回归通过 |
| KB-02 | 运营后台 | 增/改/失效/发布/回滚可用；双人复核；审计留痕；模板可回滚 |
| KB-04 | 引用溯源 | 抽查 20 条引用 100% 可定位（本地条文 + 来源链接） |
| QA-01 | 真实评测集 | ≥300 条脱敏真实案例；标注一致率 ≥90%；分层报告可复现 |
| QA-02 | 回归门禁 | 失效法条引用/高风险漏判/幻觉率超阈值阻断发布 |
| 北大法宝 | 接入与护栏 | 五类能力可用；预算/缓存/熔断/审计生效；涉密拦截；网关异常显式失败 |

---

## 9. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| 北大法宝 Token/预算未到位 | 扩容与在线核验无法启动 | 先做模型/后台/评测集框架；Token 到位后 1.6 探活再批量采集；控制台确认各工具积分单价后再定日预算 |
| 积分成本超预期 | 批量采集费用高 | 优先"关键词检索 + 精准取条"而非语义检索；Redis 缓存 7 天；日预算硬上限 + 余额告警；批量任务低峰执行 |
| 网关端点/工具名变更 | 调用失败 | 端点与工具名全部配置化（`PKULAW_ENDPOINTS_JSON` / `PKULAW_TOOLS_JSON`）+ 启动 `tools/list` 校验 + 失败显式告警 |
| 数据授权/再分发条款不明 | 合规风险 | 默认只存元数据/条文/摘要/链接；整篇文书不落库；商务确认缓存与再分发范围后再扩大 |
| 判例无全文 | 案例库内容深度有限 | 存裁判结构段摘要 + 法宝链接；标注"摘要"；文书要点由律师补充 |
| 律师标注资源不足 | T-18 延期 | 机器预标降低标注量；先做 100 条试点再扩到 300；标注模板化、按案由分批 |
| 向量重建窗口 | 检索短时不可用 | 分批重建 + 新旧并存切换；先在 staging 验证；重建失败保留旧向量 |
| 双人复核人力瓶颈 | 发布慢 | 复核队列 + 批量通过（仍逐条留痕）；明确运营与复核角色排班 |
| 误把外部数据当权威 | 引用错误 | 外部数据只进草稿；发布需人工复核；铁律②本地 `validity` 硬判定不放松 |

---

## 10. 待确认事项（需业务/商务决策）

1. **北大法宝账号与 Token**：是否已有企业账号/应用？预算额度（积分充值）与日调用上限由谁审批？
2. **数据授权范围**：合同是否允许本地缓存法规条文/裁判摘要及保留期限？是否允许在交付物中展示摘要（附链接）？
3. **是否采购"法规更新推送"**（hegui 数据 API）或采用每周轮询版本链？
4. **律师标注资源**：参与律师人数、可投入工时、排期；脱敏责任主体（律所行政 or 项目组）？
5. **评测集样本来源**：已办结案件（需当事人同意）比例 vs 公开裁判文书改写比例？
6. **运营角色人选**：`kb_operator` / `kb_reviewer` 分别由谁担任（需至少 2 人）？
7. **判例全文**：是否需要走商务定制获取裁判文书全文（成本与合规评估）？

---

## 附录 A：新增/变更环境变量

```dotenv
# ---- 北大法宝 MCP ----
PKULAW_ENABLED=true
PKULAW_TOKEN=
PKULAW_GATEWAY_BASE=https://apim-gateway.pkulaw.com
PKULAW_ENDPOINT=/mcp-law-agg/mcp
PKULAW_TOOLS_JSON=
PKULAW_TIMEOUT_SECONDS=20
PKULAW_DAILY_CALL_BUDGET=40
PKULAW_CACHE_TTL_SECONDS=604800
PKULAW_SECRET_CASE_BLOCK=true
```

## 附录 B：参考来源（2026-12-27 公开信息）

- 北大法宝 MCP 智能法律服务平台：https://mcp.pkulaw.com/ （应用中心 `/apis`、接入指南 `/docs`）
- 法规与法条沿革服务说明：https://mcp.pkulaw.com/apis/2089604274282696704
- 官方 CLI：`@pkulaw/mcp-cli`（npm，MIT，需 Node ≥18；Token 与 MCP 共用）
- 北大法宝服务协议（禁止程序化抓取条款）：https://www.pkulaw.com/helpcenter/commonText/0606
- 企业合规数据 API（商务）：https://hegui.pkulaw.com
- 老 OpenAPI 列表：http://openapi.pkulaw.cn/
- 说明：端点路径、工具名、积分单价与试用规则以控制台与 `tools/list` 实际返回为准；本方案适配层已按"可配置"设计。
