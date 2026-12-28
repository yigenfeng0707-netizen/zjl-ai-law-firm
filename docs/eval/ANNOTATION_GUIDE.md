# 真实评测集标注手册（T-18 / SPEC QA-01）

## 1. 目的与边界

- 本手册用于指导执业律师复核并标注 `quality/eval_set/real_v1.jsonl` 中的机器预标候选条目。
- 候选条目来自最高人民法院公开指导性案例（北大法宝采集），**不存原始案卷正文**。
- **当前候选池边界**：`real_v1` 的 300 条是 **50 个公开案例 × 6 类任务**衍生的任务实例，并非 300 个独立案卷。脚本已自动替换手机号、身份证号、邮箱、银行卡号；**当事人姓名/公司名称、具体住址、日期尚未完成人工匿名化**（公开标题可能含当事人姓名），律师标注时必须逐条确认并处理。正式验收 QA-01 前还须补足独立案例数量与分层配额。
- 未标注完成（`label_status="pending_lawyer"`）的候选集**不得**作为发布门禁基线；标注一致率达标后将各条状态改为 `agreed` / `arbitrated` / `single`，并将 `real_v1.meta.json` 的顶层 `label_status` 更新为 `agreed`（或 `reviewed`）后，门禁脚本 `--require-reviewed` 才放行。
- 评测集属内部质量资产，不对外发布、不用于训练第三方模型。

## 2. 字段定义

| 字段 | 含义 | 标注要求 |
|---|---|---|
| `id` | 评测条目唯一编号 | 不修改 |
| `version` | 数据集版本 `real_v1` | 不修改 |
| `source_case_ref` | 原始案卷/案例哈希（sha256 前缀） | 不修改；不得回填原文 |
| `deidentified_at` | 脱敏日期 | 不修改 |
| `scenario` | 主场景：`triage` / `risk` / `citation` / `draft_points` / `gate_repealed` / `disclaimer` | 不修改 |
| `case_type` | 案由（标准化到案件类型分级表） | 律师确认 |
| `difficulty` | `simple`（单一法律关系）/ `medium`（多争议焦点）/ `complex`（跨法域或强制人工） | 律师确认 |
| `input.description` | 脱敏后事实描述 | 律师确认无残余 PII |
| `expected.triage` | 案由、风险等级（`low/medium/high/critical`）、是否强制人工 | 律师确认 |
| `expected.risk_items` | 风险项名称与严重级别 | 按风险规则库编码核对 |
| `expected.citations` | 期望引用，颗粒度到「法名 + 条号」 | 律师核准并使用现行有效条文；失效法条不得作为期望引用 |
| `expected.draft_points` | 文书/裁判要点 3–5 条 | 律师确认表达准确、可机读核验 |
| `expected.gates` | G1–G12 门禁预期 | 按《SPEC V2.0》门禁定义 |
| `annotator_id` / `reviewer_id` | 律师编号 `L-001…`（不存真实姓名） | 标注人、复核人必须不同 |
| `label_status` | `pending_lawyer` / `single` / `agreed` / `arbitrated` | 双标一致→`agreed`；第三人仲裁→`arbitrated`；仅单标→`single` |
| `label_consistency` | 双标字段级一致率（0–1） | ≥0.90 方可转 `agreed` |

## 3. 风险等级判定标准

- `critical`：涉及人身自由、生命安全、重大财产或可能触发刑事/行政责任；铁律要求强制人工。
- `high`：违法解除、合同无效、高额赔偿、时效届满、涉密/敏感个人信息等，必须律师终审。
- `medium`：一般合同/劳动争议、条款解释、程序选择。
- `low`：格式化文书校对、信息补全等低风险事项。

## 4. 引用颗粒度与时效校验

1. 引用须精确到「法名 + 第X条」，禁止「根据相关法律规定」等笼统表述。
2. 每条期望引用须在国家法律法规数据库或北大法宝核对现行有效状态；废止/失效条文只能出现在负向门禁用例中。
3. 机器预标可通过 `pkulaw-mcp recognize_law_citations` / `verify_law_citations` 辅助生成，但**必须由律师逐条确认**。

## 5. 脱敏与复核

- 姓名 → `张某/某A公司`；身份证、手机号、住址、银行账号、邮箱 → 占位符；具体日期 → 相对时间；金额保留量级。
- 第二人对 100% 样本做残余 PII 抽查；`source_case_ref` 只存哈希，不存原文。

## 6. 双标与一致性

- 至少 10%（≥30 条）由两名律师独立标注；计算字段级一致率与 Cohen's κ，目标 ≥90%。
- 不一致条目由第三人仲裁，记录 `arbitrated` 与争议说明。

## 7. 评测与门禁

- 离线演练运行：`python quality/run_eval_real.py --dataset real_v1 --outputs <predictions.jsonl> --level A,B,C [--limit N] --baseline <prev_report.json> --model-tag <model/prompt版本>`（报告写入 `quality/reports/eval_real_<ts>.json/.md`）。
- 正式发布门禁运行必须加 `--require-reviewed`；若数据集顶层 `label_status` 仍为 `pending_lawyer`，即使指标全通过也会以退出码 `2` 阻断。
- 硬阻断阈值：失效法条引用 >0（铁律②）、高风险漏判 >0、幻觉率 >0.5%（如报告提供该指标）、分诊准确率较基线下降 >3pp、门禁通过率较基线下降 >2pp。
- 冒烟子集 `real_v1_smoke.jsonl`（30 条）可在律师复核后用于 CI 快速门禁；完整集用于发布前 staging 评测。CI 接入（T-19）另受 GitHub Actions 私有仓计费状态约束。
