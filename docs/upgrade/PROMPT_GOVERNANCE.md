# 提示词与模型变更治理规范（V3.0 R2-09 / LAW-03）

> 适用：所有调用 LLM 的 Agent（Intake / Fact / Triage / Ontology / Risk / RedTeam / Research / Draft）。
> 配套代码：`backend/app/agents/prompt_registry.py`、`backend/app/agents/base.py`。

## 1. 登记表（唯一事实源）

- 文件：`backend/app/agents/prompt_registry.py` 中的 `PROMPT_MANIFEST`。
- 每个 LLM Agent 必须登记：`prompt_id`、`version`（MAJOR.MINOR）、`reviewed_by`、`reviewed_at`（YYYY-MM-DD）、`note`。
- 校验命令：
  ```bash
  python -m backend.app.agents.prompt_registry --check
  python -m backend.app.agents.prompt_registry --json
  ```
- `--json` 输出包含 `manifest_sha256`，作为本次发布/回归报告的口径基线。

## 2. 变更流程（提示词/系统提示/模型路由/兜底策略）

1. **提出变更**：在变更单写明范围、涉及 Agent、预期影响、回滚方案。
2. **版本处理**：
   - 仅措辞/格式微调：`version` 的 MINOR +1（如 1.0 → 1.1）；
   - 改变输出约束、判定逻辑或角色设定：MAJOR +1（如 1.0 → 2.0）。
   - 同步更新 `reviewed_by` / `reviewed_at`（真实评审人/日期）。
3. **回归门禁**（必须全部通过后才允许发布）：
   ```bash
   python -m backend.app.agents.prompt_registry --check
   bash ops/ci/gate.sh                      # lint + 单测 + 覆盖率 + 依赖扫描
   python quality/run_regression.py --level A,B,C
   python quality/run_redteam.py            # 注入/越权/泄密/违规承诺对抗
   ```
   真实评测试点集（`quality/eval_set/real_v1*`，律师复核后）纳入 staging 发布前回归；未复核集不得作为正式门禁。
4. **报告归档**：将命令输出/报告归档到 `quality/reports/`，文件名建议 `prompt_change_<日期>_<prompt_id>_v<版本>.md`，包含：
   - `manifest_sha256`、变更前后版本、模型/路由配置；
   - 单测/覆盖率结果、回归/红队指标；
   - 是否降级/兜底、回滚点。
5. **发布**：按 `docs/upgrade/R1_RUNBOOK.md` 执行部署与回滚；生产环境如果出现未登记 Agent 调用 LLM，直接拒绝（`PROMPT_VERSION_MISSING`）。

## 3. 运行时留痕（可追溯）

- `BaseAgent.llm_complete()` 每次调用记录：
  - `prompt_id` / `prompt_version`
  - `prompt_sha256` / `system_sha256`
  - `model` / `tier` / `latency_ms` / `fallback` / `mock`
- 元数据写入 `agent_runs.model_meta`（JSON），随 `AgentRun` 持久化，可用于：
  - 复盘“某次输出用了哪个 prompt 版本/模型/是否兜底”；
  - 统计解析失败率、降级率、兜底率与耗时（R3-07 漂移监测的数据来源）；
  - 识别 prompt 文本被改动但未提升版本的情况（`prompt_sha256` 会变化）。
- 生产环境未在登记表的 Agent 调用 LLM 会直接抛出 `PROMPT_VERSION_MISSING`（失败安全，转人工）。

## 4. 当前基线（2026-12-28）

| Agent | prompt_id | 版本 | 登记日期 |
|---|---|---|---|
| IntakeAgent | intake.extract | 1.0 | 2026-12-28 |
| FactAgent | fact.extract | 1.0 | 2026-12-28 |
| TriageAgent | triage.classify | 1.0 | 2026-12-28 |
| OntologyAgent | ontology.recall | 1.0 | 2026-12-28 |
| RiskAgent | risk.analyze | 1.0 | 2026-12-28 |
| RedTeamAgent | red_team.attack | 1.0 | 2026-12-28 |
| ResearchAgent | research.summarize | 1.0 | 2026-12-28 |
| DraftAgent | draft.fill | 1.0 | 2026-12-28 |

## 5. 禁止事项

- 禁止绕过 `prompt_registry` 直接在生产调用未登记提示词；
- 禁止修改提示词后不提升版本/不做回归即发布；
- 禁止将 `fallback`/`mock` 结果作为正式法律结论（仅 assisted 草稿或降级人工）。
