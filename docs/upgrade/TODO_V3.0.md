# 紫荆莲AI律所 · 升级 TODO 清单 V3.0

> 配套规格：`docs/upgrade/SPEC_V3.0.md`
> 基线：commit `5877793`，`pytest tests/unit --no-cov` → 191 passed（2026-12-28 复核）
> 估算单位：人日（1 人日 ≈ 1 名熟悉本仓库的工程师 1 天）；优先级：`P0` 阻断上线/推广 → `P1` 核心能力 → `P2` 体验与优化
> 状态：`[ ]` 待办 / `[~]` 进行中 / `[x]` 完成 / `[!]` 阻塞（外部依赖）
> **生产交付收口入口（2026-12-29）**：若目标是把已有能力真正上线并交付客户验收，请优先执行 `docs/upgrade/SPEC_DELIVERY.md` 与 `docs/upgrade/TODO_DELIVERY.md`（统一终稿哈希收口、EXT 解锁台账与 G0~G4 交付门禁）；本文件保留作为 V3.0 功能路线总台账。
> **规则**：本清单是 V3.0 期间剩余工作的唯一台账；`TODO_V2.0.md` 已完成项保留作证据，未完成项按本清单继续推进。

---

## 总览

| Release | 周次 | 主题 | 估算人日 | 退出里程碑 |
|---|---|---|---|---|
| **R1** | 第 1–2 周 | 上线收官 | 13 | M1：生产可信基线与 staging 就绪 |
| **R2** | 第 3–6 周 | 可信法律能力 | 26（不含条件项） | M2：真实试评 + 安全合规硬门槛 |
| **R3** | 第 7–10 周 | 体验与运营闭环 | 27 | M3：律师日常可用 + 可观测 |
| **R4** | 第 11–16 周 | 可复制推广 | 27 | M4：3 家试点 + 复制包 + Go/No-Go |
| **缓冲** | — | 评审/联调/外部等待 | ~12（约 13%） | — |
| **合计** | 16 周 | — | **≈105 人日** | — |

**外部依赖门禁（每条均需指定负责人与截止周）**

| 依赖 | 需要谁 | 截止 | 未到位降级方案 |
|---|---|---|---|
| 生产 4C8G 升级预算与窗口 | 老板/财务 | W1 | 旧机先做 staging，生产限额优化并禁止并发构建（风险接受需书面） |
| 知识发布策略拍板 | 业务负责人 | W1 | 官方国家库 `published` 基线 + 法宝源全部 `draft` 保守执行 |
| 异地备份对象存储凭据 | 运维/账号管理员 | W2 | 加密 rsync 到第二存储介质/第二机房 + 月度离线磁盘 |
| GitHub Actions 计费恢复（或换仓库套餐） | 账号管理员 | W1 | 自托管 runner 执行同一门禁脚本 + 发布脚本硬校验 |
| 律师标注（100 条试点，≥30 双标） | 牵头律师 + 2 兼职 | W3–W5 | 先做机器预标 + 内部双人复核（不标 `reviewed`，不作正式门禁） |
| 私有模型硬件/预算 | 老板/财务 | W4 | 保持 SECRET 案件拒绝策略，更新产品说明 |
| CA 签章选型/合同 | 商务/法务 | W6 | 维持演示样章 + `legal_effect=false`，禁止效力宣称 |
| 首批 2–3 家种子律所 | 业务/商务 | W10 | 先内部第二租户模拟演练，准备名单后再开 |

---

## R1（第 1–2 周）上线收官 — 13 人日

**目标**：把已完成的 T-15/T-16 代码、知识库与运维能力真正落到生产，建立 staging 与不依赖单点 CI 的发布门禁。

> **2026-12-28 本地准备进展（待执行生产侧）**：已补强 `ops/deploy/deploy_prod.sh`（预检/前端构建/发布前备份/自动迁移/快照与发布元数据）、新增 `ops/deploy/preflight.sh`、`ops/deploy/rollout_kb_prod.sh`、`ops/deploy/smoke_prod.sh`、`ops/ci/gate.sh`、`backend/app/knowledge/verify_rollout.py`；种子新增 `--commercial-draft`（V3.0 LAW-01 商业源入草稿区）；`.env.example` 补齐配置项；`ops/SOP.md` 对齐实际脚本；操作手册见 `docs/upgrade/R1_RUNBOOK.md`。生产迁移/发布/验收待按手册在窗口执行。
>
> **本轮未提交加固（仍不视为 R1 完成）**：① 修复 `deploy_prod.sh` 快照漏打 `alembic/`、`alembic.ini` 且忽略 `tar` 失败的问题；② 重构 `rollback_prod.sh` 为先切旧镜像并验证健康、再清理宿主受管目录恢复完整快照（防新旧文件混合树），不自动 downgrade DB；③ 修复 Windows PowerShell 预检误命中 WSL bash，并加 Alembic 单 head 检查；④ PG16 一次性容器完成 `0005→0009` 升级/降级/再升级、`origin/master` 旧 ORM 兼容与 `rollback_prod.sh` mock shell 验证（证据 `quality/reports/migration_rollback_20261228.md`）。注意：回滚到旧容器后禁止执行旧版 `alembic current/upgrade`。R1-02 生产/staging 真实窗口演练仍未执行。

| ID | 任务 | SPEC | 优先级 | 估算 | 依赖 | 验收标准 |
|---|---|---|---|---|---|---|
| R1-01 | 生产升级 4C8G + staging 分层（旧 2C2G 作 staging；独立 DB/桶/支付 mock） | OPS-01 | P0 | 1.5d | 升级预算/窗口 | 双环境 `/api/v1/health` 正常；staging 无生产连接；冒烟记录归档 |
| R1-02 | 生产发布前快照 + 回滚复核（版本化制品 `releases/<sha>.tar.gz`、镜像 tag） | OPS-02 | P0 | 1.0d | R1-01 | 发布/回滚各演练 1 次，回滚 ≤5 分钟且健康校验通过 |
| R1-03 | 知识发布策略落地 + 生产种子导入（官方源 published 基线；法宝源 draft） | LAW-01 | P0 | 2.0d | 策略拍板；R1-01 | 生产库统计与 dry-run 一致；无未复核法宝条目 published；导入日志归档 |
| R1-04 | 生产真实 embedding 重建 + 检索回归 | LAW-01 / KB-03 | P0 | 1.0d | R1-03 | 向量模型与生产配置一致；检索回归通过；无静默 Mock 回退 |
| R1-05 | 部署 T-16 知识运营后台前后端 + 浏览器端双人实操验收 | KB-02 | P0 | 1.0d | R1-01 | 完成"新增/编辑→提交→复核→发布→回滚→失效"全流程并留审计 |
| R1-06 | 20 条引用抽查（本地条文 + 来源链接） | KB-04 | P0 | 0.5d | R1-04 | 抽查 20/20 可定位到具体条文与版本；报告归档 `quality/reports/` |
| R1-07 | 异地备份启用 + 月度恢复演练排期 | OPS-03 | P0 | 1.5d | 对象存储凭据（或降级） | 连续 7 日备份校验通过；恢复演练 `intact=true`；日历/任务已排期 |
| R1-08 | CI 门禁落地（master 分支保护 + 自托管 runner 备用通道 + 测试/覆盖率/安全扫描） | OPS-04 | P0 | 1.5d | GitHub 计费决策 | 故意注入失败可阻断；按 commit SHA 可查门禁记录；禁止 `|| true` |
| R1-09 | 监控告警演练 + 发布/回滚演练 + 事故模板与季度演练计划 | OPS-05 | P1 | 1.5d | R1-01 | 停服/高内存演练 5 分钟内告警；`ops/postmortems/` 模板存在；演练留痕 |
| R1-10 | R1 验收会与台账更新（SPEC/TODO/README） | — | P1 | 0.5d | R1-01~09 | 退出标准全部勾选；遗留项明确owner与截止日 |
| R1-11 | 清理测试/遗留文件与仓库卫生（未跟踪文件核对、配置模板对齐） | — | P2 | 0.5d | — | `git status` 干净或已解释；`.env.example` 与配置项一致 |

**R1 退出标准**：M1 达成——生产完成知识库/运营上线并可引用追溯；staging 可用；异地备份与恢复演练通过；CI 门禁不依赖单点；发布回滚演练通过。

> **R1-08 CI 进展（2026-12-28）**：经所有者明确指令仓库已转公开（公开前密钥/`.env` 历史扫描干净），Windows 用户级 `GH_TOKEN` 与 gh 凭据已更正为 `yigenfeng0707-netizen`（Trae GitHub 插件云端 OAuth 连接器仍绑定 `fengyigen0707`，在会话工具进程中注入进程级 `GH_TOKEN`，彻底换绑需重新 OAuth 授权连接器并新开窗口）。托管 GitHub Actions 已真实执行；修复 pip-audit 误审本地包、迁移缺 `SECRET_KEY`、Runner 预装旧 `setuptools` 后，提交 `f7e00c7` 的 [Actions run 52277531607](https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52277531607) **5 个 job 全绿**（lint / unit-test / security-scan / integration-test / build）。审计另查出 `python-jose`/`ecdsa` 无修复版 CVE 链，已替换为 `PyJWT`（HS 算法白名单）移除，Pillow 不可达 CVE 采用单一编号豁免 + AST 守卫。`master` 分支保护已开启（5 个必需检查、`allow_force_pushes=false`、`allow_deletions=false`，`enforce_admins=false` 保留所有者管理员紧急推送）。R1-08 在自托管 runner 备用通道与非管理员 PR 阻断实测完成前仍保持未完成。

---

## R2（第 3–6 周）可信法律能力 — 26 人日（不含条件实施项）

**目标**：拿到真实质量数据；补齐 MFA/Cookie/审计锚定/PIPIA 等推广合规硬门槛；对涉密模型与 CA 签章做决策并落地可行部分。

> **2026-12-28 进展**：R2-04 TOTP MFA 已完成代码与单测（迁移 `0006_user_mfa`；`/auth/mfa/setup|enable|disable`；登录二次验证支持 6 位动态码/一次性恢复码；密钥字段加密、恢复码 HMAC 摘要存储；启用/关闭/失败均写审计；前端登录支持 MFA 提示与工具箱 MFA 设置面板）；R2-05 Cookie 会话已完成：access/refresh 改 httpOnly Cookie（生产 Secure），新增同源 CSRF 双提交校验（Cookie 认证写请求强制），前端移除 localStorage 令牌并支持 Cookie 刷新/登出；R2-06 已完成代码部分：`backend/app/audit/anchor.py` 每日根锚定（全链校验/签名/异地目录复制/离线验签/联库回查）、`verify_chain` 改为全量扫描、`ops/monitor/anchor_audit.sh` 与生产 compose 锚定目录挂载（外部 WORM 凭据与 cron 上线待部署）；R2-07 已完成 `docs/compliance/PIPIA.md` 初评报告（待法务签字与生产演练）；R2-08 已完成代码与单测：关单/全额退款/日终对账接口、发票字段（迁移 `0007_payment_refund`）、支付宝 mock/真实退款调用、前端支付页关单/退款/对账入口（沙箱实测待真实密钥）；R2-09 已完成：`prompt_registry.py` 提示词版本登记表 + `BaseAgent.llm_complete` 运行时记录 prompt_id/version/sha256/model/tier/fallback 至 `agent_runs.model_meta`，生产未登记即拒绝（`PROMPT_VERSION_MISSING`），新增 `docs/upgrade/PROMPT_GOVERNANCE.md`；R2-12 已出基线检查表 `docs/upgrade/SECURITY_BASELINE.md`（主机/密钥项待生产执行）；当时全量单测 212 passed；叠加本轮 SECRET/数字员工加固后全量单测 **229 passed、覆盖率 80.14%**、PG16+Redis 集成测试 **9 passed**。管理员开启率/生产推广待部署后执行。
>
> **LAW-04 案件级 SECRET 门禁修复（本轮未提交）**：代码审计确认原 `/workbench/cases/start` 固定写入 `Case.level=secret` 却把原始委托交给公域 `IntakeAgent`，不符合铁律⑥。现已落地三层显式拒绝（工作台/建案密级与入参脱敏检查、Celery worker 对存量队列任务兜底拦截并写审计/置 blocked、数字员工绑定 SECRET 案件零 LLM 调用转人工），并允许 `CaseCreateRequest`/`StartRequest` 显式声明 `level="internal"|"public"`。注意：当前底层 Agent 仍按类属性 `internal` 选模型，故即便配置 `LLM_PRIVATE_ENABLED=true` 也不会仅凭开关放行 SECRET，须完成私有模型端到端路由验证（R2-10 后续实施项）。

### 2.1 真实评测集与门禁

| ID | 任务 | SPEC | 优先级 | 估算 | 依赖 | 验收标准 |
|---|---|---|---|---|---|---|
| R2-01 | 真实评测试点 100 条（脱敏、匿名化、按案由×难度分层，机器预标） | LAW-02 | P0 | 3.0d | 律师牵头人；数据来源授权 | 100 条入库 `quality/eval_set/`；姓名匿名化 + 第二人残余 PII 复核记录；meta 记录 SHA-256 与 caveat |
| R2-02 | 30 条双标与一致率统计（κ/字段一致率 ≥90%，争议仲裁） | LAW-02 | P0 | 2.0d（协调） | R2-01；律师工时 | 一致率报告归档；`label_status` 更新依据可查；仲裁记录完整 |
| R2-03 | `run_eval_real.py` 试点集报告 + `--require-reviewed` 门禁接入 staging/CI smoke | LAW-02 / QA-01 | P0 | 1.5d | R2-02 | 分层指标报告产出；未复核数据强制退出码 2；劣化注入可阻断 |

### 2.2 安全与合规

| ID | 任务 | SPEC | 优先级 | 估算 | 依赖 | 验收标准 |
|---|---|---|---|---|---|---|
| R2-04 | TOTP MFA（管理员/律师；启用/关闭/恢复码；审计） | SEC-01 | P0 | 3.0d | — | 登录流程集成测试通过；关闭 MFA 有审计；管理员开启率 100% |
| R2-05 | 前端令牌改 httpOnly+Secure+SameSite Cookie（或 BFF）+ CSRF 同步回归 | SEC-01 | P0 | 3.0d | R2-04 协调 | JS 无法读取 refresh/access；CSRF 回归全绿；旧 localStorage 令牌迁移/失效 |
| R2-06 | 审计根哈希日签名与外置锚定 + 离线验签工具 + 保留期归档任务 | SEC-02 | P0 | 3.0d | 对象存储/独立存储凭据 | 离线验签通过；`/audit/verify` intact；归档任务有运行记录 |
| R2-07 | PIPIA 文档 + 数据主体请求演练（查阅/复制/更正/删除/撤回）+ 销毁干跑 | SEC-03 | P0 | 2.0d | 法务/合规评审 | PIPIA 归档 `docs/compliance/`；接口演练记录；销毁干跑报告 |
| R2-08 | 支付闭环：退款、关单、每日对账任务（沙箱/模拟验收）、差异告警 | P1-13 | P1 | 3.0d | 支付宝审核状态 | 沙箱退款与对账通过；重复回调幂等；差异告警可触发 |
| R2-09 | 模型/提示治理：Agent prompt 版本化、变更回归（合成集 + 试点集）、记录模型/耗时/兜底 | LAW-03 | P1 | 1.5d | R2-03 | 变更可追溯；回归报告归档；异常注入测试通过 |
| R2-10 | 私有模型可行性评审（硬件/成本/模型/合规）并形成决策纪要；通过则部署并验证 | LAW-04 | P1 | 2.0d 评审（实施另计 4d） | 预算/硬件 | 评审纪要归档；若部署：SECRET 端到端 + 零公域请求证据；未通过维持拒绝 |
| R2-11 | CA 电子签章选型与沙箱验证（合同到位后实施）；未接入则全量检查样章/文案标注 | LAW-05 | P1 | 2.0d（对接） | 商务/合同 | 试用/合同状态记录；样章 `legal_effect=false` 与文案抽查 100% 通过 |
| R2-12 | 密钥与主机加固：SSH 禁密码、最小权限、密钥轮换清单演练、依赖漏洞复核 | SEC-04 | P1 | 1.0d | 运维 | 安全基线检查表全通过；轮换演练记录 |

**R2 退出标准**：M2 达成——100 条试评与双标报告达标并接入门禁；MFA/Cookie/审计锚定/PIPIA 完成；支付闭环可用（沙箱）；私有模型与 CA 有明确决策并落地可行部分。

---

## R3（第 7–10 周）体验与运营闭环 — 27 人日

**目标**：补齐律师日常操作闭环与客户可见性，建立自动回归与线上质量/成本可观测。

| ID | 任务 | SPEC | 优先级 | 估算 | 依赖 | 验收标准 |
|---|---|---|---|---|---|---|
| R3-01（代码完成，待生产验收） | 文书工作台：在线预览/编辑/批注/版本对比/AI 建议采纳拒绝/乐观锁 | UX-01 / DATA-02 | P1 | 6.0d | MinIO 文档链路已有 | 完成"改稿→批注→终审→导出"E2E；版本可回看 diff；终审绑定版本哈希 |
| R3-02（代码完成，待生产验收） | 上传→OCR→结构化→入卷（PDF/图片，进度、重试、置信度提示） | UX-02 / DATA-03 | P1 | 4.0d | 对象存储与 OCR 已就绪 | 图片与 PDF 各 1 例入卷成功；越权下载 403；失败可重试 |
| R3-03（代码完成，待生产验收） | 通知中心：待审/门禁失败/支付成功/任务完成（站内信必达 + 邮件可选） | UX-03 | P1 | 3.0d | — | 事件 1 分钟内可见；未读数/跳转正常；失败重试 |
| R3-04（代码完成，待生产验收） | 客户门户 MVP（独立客户角色；进度/终审文书/支付记录；审计留痕） | P2-6 / UX-04 | P1 | 4.0d | R3-01 | 越权访问他人案件 403/404；门户 E2E 通过 |
| R3-05（代码完成，本地 E2E 6/6 通过，CI 门禁已配置） | Playwright E2E ≥5 条主链路 + 前端健壮性/可访问性 | UX-05 / QA-04 | P1 | 4.0d | R3-01~04 至少核心链路 | E2E 在门禁稳定通过；错误边界/加载态/键盘可达达标 |
| R3-06（代码完成，待生产联调） | OTel 接线：FastAPI/httpx/Celery/LangGraph span + trace_id 全链路 | OBS-01/03 | P1 | 3.0d | — | 一次案件流完整 span 树可见；按 trace_id 检索日志成功；敏感字段脱敏 |
| R3-07（代码完成，线上30天指标待发布后观测） | 线上漂移监测 + 成本看板（按租户/案件/模型；日/月阈值告警） | QA-01 / OBS-02/04 | P1 | 3.0d | R3-06 可选 | 报表与看板可见；超阈值告警触发测试通过；预算拒绝逻辑回归 |

> **R3 进度说明（2026-12-28 代码就绪）**：R3-01 / R3-03 / R3-06 / R3-07 四项代码与前端页面已完成，迁移 `0010_r3_ops_workbench` 已在临时 PG16 容器实测升级/回退/再升级通过，单测 241 passed（覆盖率 81%）、pip-audit 无新增漏洞。**仍未勾选完成的原因**：① 代码尚未发布到生产（生产仍停留 `0004_lawyer_review` 迁移，受 R1-01 生产 4C8G 升级预算/窗口约束）；② R3-07 验收含线上 30 天指标观测与周报归档，须发布上线后持续统计；③ R3-02、R3-04 后续已补齐（见下段），R3-05 亦已完成本地与 CI 门禁建设（见 R3-05 段）。实现位置：后端 `backend/app/observability/`、`backend/app/notify/`、`backend/app/api/v1/{notifications,doc_workbench,observability}.py`；前端 `notifications.tsx`、`doc-workbench.tsx`、`ops-insights.tsx`。单测文件 `tests/unit/test_r3_*.py`、`test_doc_workbench.py`。

> **R3-02 / R3-04 代码就绪说明（2026-12-28）**：新增迁移 `0011_r3_evidence_portal`（`evidence_items` + `client_portal_accounts`），已在临时 PG16 容器实测 `0001→0011` 升级、`0011→0010` 回退、再升级通过（回滚仅删两张新表，不影响既有表；权限点由 `seed_rbac` 幂等维护）。R3-02 支持 PDF（内嵌文本层直接 `pypdfium2` 提取，扫描页渲染后 OCR）与图片上传 → MinIO 加密存储 → OCR → 规则结构化（脱敏后文本存 `ocr_text_sanitized`）→ 证据清单；进度轮询、低置信度人工核对提示、失败重试（复用原件）与 broker 不可达亚秒级内联降级已实现。R3-04 采用独立 `portal:access` 权限与 `ClientPortalAccount` 绑定（不复用内部 `case_members`），客户仅可看本人案件进度里程碑、终审且哈希绑定有效的文书与本人支付记录；草稿/批注/AI 建议均不可见；同时补齐原 `/workbench/cases/{id}` 缺失的行级 `can_access_case` 校验。全量单测 **250 passed（覆盖率 82.03%）**、PG16 集成测试 **9 passed**，本机真实 MinIO 加密往返 + Windows OCR 实测中文图片/扫描 PDF 均识别成功；详见 `quality/reports/r3_02_04_local_acceptance_20261228.md`。仍待生产窗口发布并完成生产 E2E 后改标 `[x]`（R3-04 的“门户 E2E 通过”将随 R3-05 Playwright 浏览器链路一并归档）。

> **R3-05 代码就绪说明（2026-12-28）**：新增 `tests/e2e/test_main_flows_e2e.py`（`pytest.mark.e2e`，`E2E_REQUIRED=1` 时禁止 skip），隔离使用临时 SQLite + 独立 MinIO 容器 + 随机空闲端口的真实 uvicorn 与 vite preview，覆盖 6 条主链路：① 登录守卫/标签关联/键盘焦点 outline/登录退出；② PDF 上传→OCR/文本层提取→结构化→进度 100%→原件下载→越权下载与访问他人案件 403；③ 文书新建→改稿 v2→批注→diff 对比→终审哈希绑定→导出；④ 通知中心未读角标与全部已读；⑤ 客户门户隔离（仅终审文书可见、草稿与内部导航不可见、在线预览/下载/支付金额/他人案件 404）；⑥ 未绑定门户空态引导 + 前 2 次网络中断 GET 自动重试恢复。同步修复两处前端缺陷：案件列表页补挂全局 `Header`（原页面登录后无导航/退出入口）、登录页 `useEffect` 漏依赖数组导致每次渲染强制跳 `/cases` 覆盖客户角色 `/portal` 跳转（已改为按角色路由并仅挂载时执行）；新增 `ErrorBoundary` 全局错误兜底页与幂等 GET 502/503/504 退避重试，`vite.config.ts` 支持 `preview` 代理与 `E2E_API_TARGET`。`.github/workflows/ci.yml` 新增 `e2e` job（Node 22 + Chromium + Docker MinIO，失败上传截图/日志产物），并纳入 `build` 依赖。本地验证：`E2E_REQUIRED=1` 下连续两轮全量 **6 passed**（约 28–30s/轮，含完整 `npm run build`），单测 **251 passed（覆盖率 82.03%）**，`ruff check/format` 通过，OSV 查询 `playwright==1.66.1` 无已知漏洞。T-21、T-35 随代码同步就绪，仍待生产窗口发布后做线上验收。

**R3 退出标准**：M3 达成——文书工作台、上传入卷、通知、客户门户可用；E2E 自动回归生效；OTel、漂移与成本看板上线。

---

## R4（第 11–16 周）可复制推广 — 27 人日

**目标**：渐进式多租户、标准交付包、容量基线、运营培训与合规包，完成 1 标杆 + 3 种子所试点并做 Go/No-Go 评审。

| ID | 任务 | SPEC | 优先级 | 估算 | 依赖 | 验收标准 |
|---|---|---|---|---|---|---|
| R4-01（代码完成，待生产验收） | 渐进式租户化：`tenant_id` 加表迁移 + 默认租户 + 查询层强制过滤 + 对象存储前缀 + 隔离测试 | SCALE-01 / SEC-05 | P0 | 8.0d | R3 完成、全量备份 | 旧单租户部署无感升级；跨租户 API 自动化测试 0 绕过；抽样表无缺 `tenant_id` |
| R4-02（代码与文档完成，待生产验收） | 标准交付包与开通 SOP（模板化部署/配置清单/初始化/升级回滚/开通检查单） | SCALE-02 | P0 | 4.0d | R4-01 | 干净环境从零部署跑通冒烟；计时 ≤1 人日；文档版本化 |
| R4-03（本机基线与扩容阈值完成，待4C8G实测校准） | 容量与性能压测（50 并发 / 100 案件/日基线；4C8G 报告与 8C16G 阈值） | SCALE-03 | P1 | 3.0d | R1-01、R4-01 | 压测报告归档；P50/P95、瓶颈、扩容阈值写入 SOP；队列/限流验证 |
| R4-04（模板完成，培训实操与法务评审待外部） | 运营/培训/合规三件套：操作手册、培训课件+考核、合规文件包、月报模板、值班排班 | SCALE-04 | P1 | 4.0d | 法务/业务 | 完成 1 次培训与考核记录；首期运营月报产出；合规包评审通过 |
| R4-05（外部依赖：试点律所名单与试点运行，不假完成） | 种子所试点开通与首案陪跑（2–3 家）；问题清单与迭代闭环 | — | P1 | 4.0d | 试点名单、R4-02 | 试点 30 天记录；首案陪跑表；P0/P1 问题关闭或排期 |
| R4-06（报价模型与测算脚本完成，试点成本复盘待外部） | 计费与单位经济模型（单案成本、套餐/报价口径、3 家试点成本复盘） | SCALE-05 | P1 | 2.0d | R3-07、R4-05 | 成本看板支撑报价表；试点成本与报价复盘报告 |
| R4-07（探针/PDB清单静态校验完成；外部依赖：测试集群 apply 与推广评审） | K8s 可行性验证（仅测试集群，不作为默认形态）；压测/探针/PDB 清单校验 | P2-7 | P2 | 2.0d（条件） | 有测试集群 | 测试集群 apply 通过；输出是否采用的评审结论 |

> **R4 生产升级预检/验收工具与 K8s 静态清单校验补充（2026-12-29）**：① `verify_chain` 改为按 `id` 游标流式分页读取（默认 1000/批，内存 O(batch) 替代百万级全量 `.all()`）且只 SELECT 哈希所需 11 列（兼容 `0012` 前无 `tenant_id` 的 `0011` 库预检；默认返回签名与 `limit` 语义完全向后兼容），新增可选 `after_id` 参数（锚定链上 `id<=after_id` 尾哈希后校验新增段，用于历史存量分叉已锚定登记后的增量验链，同时保留严格全链结果绝不掩盖历史断点）并开放 `GET /audit/verify?after_id=`。② 新增 `scripts/preflight_prod_upgrade.py`（升级前只读预检：Alembic 版本、PG 连接池预算公式、真实 Redis `TEST_USE_FAKE_REDIS`、29 表迁移重号冲突预检、审计链基线锚点）与 `scripts/verify_prod_r4.py`（升级后只读验收：29 表 `tenant_id NOT NULL`、默认租户/head/复合唯一约束、ORM 29 表覆盖与运行期过滤探针、审计全链与可选增量校验），已接入 `DELIVERY_SOP.md` §6.1。在一次性全新临时 PG16+Redis 容器实测（已销毁）：`0011` 正常库预检 PASS（exit 0）；注入重号后预检精确 BLOCK（exit 2，识别 `ZJL-SELFCHK-DUP`×2）；升级至 `0012` 后验收 PASS（29/29 NOT NULL）；PG16+真实 Redis 集成测试 **10/10 passed**（报告 `quality/reports/r4_upgrade_preflight_selfcheck_20261229.md` 与三份实测 JSON）。③ R4-07 本地静态部分：`scripts/validate_k8s_manifests.py`（检查探针/resources/PDB 覆盖/镜像 tag/`TEST_USE_FAKE_REDIS`/NetworkPolicy/TLS），补齐 `k8s/platform.yaml` 中 Redis 探针、`zjl-api` 的 PDB（`minAvailable: 2`）与 ConfigMap 安全/池参数；静态校验 `PASS`（0 error，3 条 securityContext 优化提示），报告 `quality/reports/k8s_manifest_static_check_20261229.md`。诚实边界：Secret 仍为占位符（须密钥管理器注入），测试集群 apply、节点排水演练与是否采用 K8s 的评审结论仍依赖外部测试集群，不勾 `[x]`。

> **R4-03 真实云知声 LLM 网关并发与队列压测补充（2026-12-29）**：用户提供 `云知声APIscope.txt` 后实测：其 `https://ai-api.minekuai.cn/v1` key（文件编码干净无隐藏字符）在 `/models`、22/22 模型及 `/embeddings` **全部返回 401 `Incorrect API key provided`**（key 本身无效/过期/停用）。但同源官方直连 `https://maas-api.unisound.com/v1`（`.env` 现有 `LLM_FALLBACK2_KEY`）可用且覆盖清单 22 个编码中的 16 个短 ping：其中 **6 款直接 403 账户欠费**（`deepseek-v4-flash-0731/pro`、`kimi-k2.5`、`glm-5.3`、`MiniMax-M3`、`qwen3.8-flash`），**12 款第三方计费模型长文抽取因余额预扣不足秒拒 403**，而**云知声自研 `u2-flash`、`u2`、`u2-med`、`u2-radimed` 四款全部稳定可用**。基于官方直连做了零 Mock 真实压测（证据 `quality/reports/llm_gateway_real_benchmark_20261229.md` 与同名 JSON）：① 法律要素长文抽取 `u2-flash`/`u2`/`u2-med` 严格 JSON 与关键金额/天数准确率均 100%；② 并发限流拐点：`u2` 安全并发 **≤4**（并发 8 出现 14/16 HTTP 429），`u2-flash` 并发 **32** 仍 32/32 成功零 429（吞吐 **4.08 req/s**、P95 5.42s）；③ 真实 Redis+Celery（Windows 用 `-P threads` 规避 billiard `WinError 6`）`u2-flash` 并发 8 完成 16 个抽取任务 **16/16 成功、60.8 任务/分**，`u2` 并发 4 完成 12 个任务 **12/12 成功**。顺带排查发现 `.env` 一级兜底 `antdigital` 已 **402 欠费失效**、intern-ai RPM 较紧、`mrouter` `/embeddings` 报**余额 ¥0**、本地 Ollama 未启动（`u2` 系列网关也无 `/embeddings`），已在本地 `.env`（不入 Git）将两级兜底改为官方云知声 `u2-flash`/`u2` 并实测通过，SOP §8.2 已补充并发/兜底/embedding 约束。诚实边界：**生产/目标 Linux 4C8G 服务器的 `.env` 兜底链未远程修改**（需维护窗口同步核查 402 项），生产真实 embedding 端点仍未确定，充值解锁第三方模型单价确认与目标机全 16-Agent 长链路压测仍属外部依赖，R4-03 不勾 `[x]`。

> **R1-03/04/06 硅基流动真实向量与 20 条引用核验证据（2026-12-29）**：用户提供硅基流动 key（`https://api.siliconflow.cn/v1`）后实测 `BAAI/bge-m3` 可用（1024 维与 PG `vector(1024)` 一致，单次 ~92ms），已更新本地 `.env` 的 `LLM_EMBED_*`（gitignore 保护不入库）。在隔离临时 PG16/Redis 容器上、严格 `ENV=production` 模式（向量异常直接抛 `EMBED_UNAVAILABLE` 禁止回退 Mock）执行 `seed_knowledge(..., commercial_as_draft=True, rebuild_embeddings=True)`：真实 bge-m3 构建 **1,234 个知识块向量**（调用 1,240 次、105,130 tokens）；`commercial_as_draft=True` 下北大法宝 228 条法条 **100% 保持 draft**、官方源 891 条 `published`。官方 `python -m backend.app.knowledge.verify_rollout --sample 20` 实跑 **退出码 0、`passed=True`、`citation_all_ok=True`**（规模全部达标：884 现行有效/134 部去重法律/130 版本/36 发布模板/63 风险规则/43 本体实体；20/20 引用核验通过且均带国家法律法规数据库官方来源链接），检索发布守卫 0 违规；仅提示 2 条设计内待复核 warning（228 条商业草稿、判例 2/52 已发布）。随后在同一真实向量库上跑云知声真实 LLM 全管道 **150.54s** 到达 `lawyer_desk` 终审 interrupt（8 引用 0 违规、QAGate 通过、LLM `mock=0`、向量回退 Mock 告警 0），并实证上一批 `worker/tasks.py` 修复生效：Celery 返回 `status="awaiting_lawyer_review"`/`awaiting_lawyer=True`，PG `notifications` 表真实落库 1 条“案件待律师终审”通知。诚实边界：本次种子与向量重建在临时隔离库完成、尚未导入客户生产库（R1-03/04/06 不勾 `[x]`），20 条抽样为自动溯源核验（律师人工复核签字另按流程执行）。报告 `quality/reports/kb_real_embedding_and_pipeline_20261229.md` 与两份 JSON。

> **R4-03 云知声真实模型全管道端到端验证与终审通知 Bug 修复（2026-12-29）**：在隔离临时 PG16/Redis/MinIO + 独立 Celery Worker 上跑生产编译图（全程 `LlmUsageRecord.mock=0`）：① 未种法条库时 195.4s、7 次真实 LLM 调用后触发零引用硬降级 `法规检索无结果，降级人工检索`（案件 `blocked`），实证防幻觉安全降级生效；② 定向种入 57 条劳动相关法条（开发环境向量因本机 Ollama 未启动用 n-gram 回退）后 165.3s 跑过 QAGate（`passed=True`、8 条真实法条引用 0 违规、20 条事实 0 矛盾、17 条风险）并在 `lawyer_desk` `interrupt` 正常挂起（LOW=`u2-flash`、MID=`u2-med`、HIGH=`u2`，0 兜底、0 JSON 解析失败，约 3.13 万总 token，项目内置单价估算 0.4664 元/案——非云知声官方账单）。实测同时抓出并修复 `worker/tasks.py` `_awaiting_lawyer`/`_summarize` 漏判 LangGraph `__interrupt__` 的 Bug（`interrupt` 在节点 return 前挂起导致 `lawyer_result` 未入 state，原逻辑误报 `in_progress` 且漏发 `pending_review` 待律师终审通知；`/workbench/queue` 因走 `AgentRun` 表未受影响），新增 3 个单测（含真实编译图 interrupt 回归）。证据 `quality/reports/full_pipeline_real_llm_20261229.md` 与同名 JSON。生产真实神经向量端点、官方计费单价与 Linux 4C8G 目标机整案压测仍依赖外部，不勾 `[x]`。

> **全链路律师审批恢复闭环与用量节点归因补充（2026-12-29）**：在隔离临时 PG16/Redis/MinIO + 真实 uvicorn HTTP API（`127.0.0.1:18080`）+ 真实 Celery Worker（`threads`）+ 硅基流动真实 `bge-m3` 全量种子（利用 `/embeddings` 批量接口预取，1,234 块真实向量种子由 297s 串行缩短至 47.8–71.7s，批量预取本身仅 13.7–18.5s）+ 云知声真实 LLM 下，首次跑通“HTTP 登录/建案（带防重放 `X-Request-Nonce`）→ 异步跑到 `lawyer_desk` 暂停（110.39s，暂停时 `DeliveryAgent` 未运行、铁律⑤生效、`pending_review` 通知落库 1 条）→ HTTP 调用 `/workbench/cases/{id}/approve`（`approved`）跨进程恢复 PG checkpoint → 2.33s 完成交付”完整闭环：返回 `delivered=true`、生成 `delivery_id` 与 3 日内回访任务 `followup_id`、`case_status="delivered"`、`agents_done` 覆盖 16/16 个 Agent（新增落库成功的 `LawyerDeskAgent`/`DeliveryAgent`/`CaseOpsAgent`/`FinanceAgent`/`LearningAgent`）。同时修复 `LlmUsageRecord.agent_name` 恒为空缺口（`context.py` 新增 `current_agent_name` ContextVar，`BaseAgent.execute` 成对 set/reset，`record_llm_usage` 兜底读取），本案 7 次真实 LLM 调用 **100% 精确归因到节点名**（缺失率 0）、`mock=0`、fallback=0、总 token 16,700；审批全链审计 `verify_chain` 与按 `after_id` 增量校验均 `ok=True` 且断点列表为空。新增 2 个单测，全量 285 单测通过、覆盖率 82%。证据 `quality/reports/full_lifecycle_approval_real_llm_20261229.md` 与同名 JSON。诚实边界：闭环仍在本机隔离临时库验证、未导入客户生产库，相关外部项不勾 `[x]`。

> **R4-02 标准交付包与开通 SOP 说明（2026-12-29）**：交付打包器 `scripts/build_delivery_bundle.py`（生成 `MANIFEST.sha256`、`BUNDLE_INFO.json`，排除 `.env*`、`.sh` 统一 LF）、实例叠加模板 `ops/deploy/docker-compose.tenant.yml`、环境模板 `ops/deploy/env.tenant.example`、一键初始化 `ops/deploy/init_prod_host.sh`（`alembic upgrade head` 在前 → RBAC/默认租户/超管 → 知识种子 → 全栈启动 → 自动冒烟，支持 `--pull missing` 与 `PYTHON_BASE_IMAGE`/`NGINX_IMAGE`/`PREBUILT_IMAGE` 受限网络适配）、冒烟脚本 `ops/deploy/tenant_smoke.py`、幂等开通 CLI `scripts/provision_tenant.py`（带 `X-Request-Nonce`，返回 `created` 标记），以及 `docs/ops/DELIVERY_SOP.md`（九项检查单、升级回滚含 `0012` 回滚预检 SQL、计时模板）。干净环境实测（全新临时解压目录、全新 Compose 项目与全新数据卷、全新租户 `firm2_5f1dd4`）：162 文件 sha256 全对且无 `.env`，`init_prod_host.sh` **46.47s**（热缓存镜像层；全量 0001→0012 迁移约 12s、知识种子 1119 法条/1234 分块约 13s；首轮 pip 冷构建阶段记录 269.5s），第二租户幂等开通+重跑 **3.08s**，端到端含销毁 **53.2s**（验收红线 ≤1 人日），跨租户双向 403/404、非超管 `X-Tenant-Id` 403、超管 impersonate、签章覆盖、审计链 31 条完整全部通过，`down -v` 无残留。证据：`quality/reports/r4_02_delivery_acceptance_20261228.md` 与 `r4_02_clean_env_smoke_20261229_002843.json`（`success=true`）。诚实边界：演练在本机 Windows Docker Desktop（有镜像层缓存、非陌生 Linux 云主机）执行，陌生 Linux 云主机复核与生产窗口发版验收列为待办。

> **R4-03 容量与压测基线说明（2026-12-29）**：压测脚本 `scripts/load_test_r4.py`（`mixed` 隔离租户自造自清理/编号重复校验/MinIO 对象清理、`rate-limit`、`celery-queue` 独立 DB15 探针，输出 P50/P95/P99 与各状态码及错误样本）。本机（Core Ultra 5 125H / 15.7GB / Windows Docker，非 4C8G 云主机，LLM Mock）在 PG `max_connections=300`、池 `20+10`/进程下：**50 并发 60s** 2690 请求全部 200（0 5xx/0 429），P50 **1056.52ms**、P95 **2316.50ms**、新建案件 400 零重号；**100 并发 30s** 1560 请求全部 200（0 5xx），P50 **2030.59ms**、P95 **3669.87ms**；限流突发 250 请求精确 **120 放行 / 130 429**；Celery 并发=4 探针 24/24 完成、耗时 **3.244s**、并行因子 **3.70**（修复 `worker_prefetch_multiplier=1` 原默认导致的 1.19 串行退化后默认 `CELERY_PREFETCH_MULTIPLIER=8`）。压测发现并修复 6 项真实隐患：① 生产默认 `get_redis()` 落入进程内 `FakeStrictRedis`（多 worker 限流分桶、nonce 不共享）与 ZSET `str(now)` 成员覆盖丢计数（改默认真实 Redis + UUID 成员后缀 + 冻结时钟单测）；② `audit_logs.action` 超 `varchar(64)` 长路径审计静默丢失（列宽裁剪 + 保留完整 `request_path` + 日志记录 error）；③ `summary_embedding` ORM `Text` 与 PG `vector(1024)` 不符导致上传 500（改 `VectorOrText`）；④ 文书工作稿列表跨租户返回 200 空集（补 `_get_case_or_404`，隔离探针扩至 21 个 0 绕过）；⑤ 中间件同步 DB/Redis 阻塞事件循环（改 `run_in_threadpool`）；⑥ 连接池双向挤压（`pool_size`/`max_overflow`/`pool_timeout` 环境化并写入公式）；⑦ 并发写审计哈希链分叉（压测库 44,657 条审计有 11,859 个重复 `prev_hash` 致 `verify_chain` 失败，已在 `write_audit` 加 PG 事务级 advisory 锁串行化追加，新增 32 并发会话写链集成测试在干净 PG16+真实 Redis 下 10/10 通过）。阈值已写入 `ops/SOP.md` 第五章（4C8G/8C16G 标为工程推导阈值待目标 Linux 实测校准）。报告：`quality/reports/load_test_baseline_20261228.md`。

> **R4-04 / R4-06 非外部依赖部分与外部边界（2026-12-29）**：已产出 `docs/ops/OPERATIONS_TRAINING_KIT.md`（律师/律所管理员/平台运营三角色手册，`kb_operator`/`kb_reviewer` 职能诚实映射现有 RBAC 角色，20 题培训考核与答案、考核表、首案陪跑 9 步清单、月报模板、回访表、运营排班模板）、合规补充模板 `docs/compliance/AI_CONTENT_LABELING.md` 与 `DATA_PROCESSING_RETENTION.md`（均带“模板待法务审核/占位符待填”声明），并按月报模板基于本期真实试运行/压测数据产出首期报告样例 `quality/reports/ops_report_2026_12_baseline.md`（明确非生产客户数据、不虚构）。R4-06 报价测算脚本 `scripts/unit_economics_r4.py` 与 SOP §8 已落地，默认占位参数测算揭示 `basic` 3.6 万档在月 60 案下单价成本占比 **46.67%** 超 40% 红线（pro 17.5%、group 7.0% 达标），给模型预警与调整路径。外部待办不假完成：培训实操与考核签字、合规包法务评审、R4-05 种子所名单与 30 天试点陪跑、3 家试点成本复盘、R4-07 测试集群 apply 与 Go/No-Go 推广评审。

> **R4-01 代码就绪说明（2026-12-28）**：新增迁移 `0012_r4_multi_tenant`（`tenants` 主表 + 29 张业务表 `tenant_id` 非空列 + `cases` 改为 `(tenant_id, case_no)` 复合唯一 `uq_cases_tenant_case_no`，原 `llm_usage_records.tenant_id` 幂等复用并在 downgrade 保留）。所有存量业务表通过 `server_default='default'` 元数据级回填完成旧单租户无感升级，不触发 `audit_logs` / `client_timeline` 禁 UPDATE 触发器；已在临时 `pgvector/pgvector:pg16` 容器实测 `0011` 插存量用户/客户/案件/审计/时间线行 → 升级 `0012`（回填 `default`、29 表全 NOT NULL、禁改触发器仍拒绝 UPDATE、跨租户允许同 `case_no` 且同租户拒绝重号）→ 回退 `0011` → 再升级 `0012` 全通过。隔离机制：`TenantScoped` mixin + Session `do_orm_execute` 强制追加当前租户条件（覆盖 `db.get`/`select`/`update`/`delete`/聚合）与 `before_flush` 写入归属防伪造，`cross_tenant_scope()` 白名单作用域仅限全局审计哈希链/锚定/跨租户邮件队列；JWT 增加 `tid`（旧无 `tid` 令牌自动回查账号归属租户无感升级），中间件绑定请求级 `tenant_context` 并处理 `X-Tenant-Id`（非超管切换 403 `TENANT_FORBIDDEN`，超管目标不存在 404 / 停用 403）。MinIO 新上传统一 `tenants/{tid}/` 前缀，下载校验前缀归属且兼容存量无前缀对象。SCALE-01 租户管理后台 `/api/v1/tenants`（创建含初始 admin、列表、详情、用量统计、配额、停用/恢复、配置覆盖：品牌/签章 `seal_org_name`+`seal_no`/知识模块开关/模型端点与非密钥模型名/支付开关/角色中文名，禁止覆盖 `api_key` 等敏感键）；签章生成与盖章已读取租户级签章覆盖，案件创建与注册接入 `max_cases`/`max_users` 配额（403 `TENANT_QUOTA_EXCEEDED`），停用租户拒绝登录与请求（403 `TENANT_SUSPENDED`）。顺带修复 CRM 客户时间线/工单/回访对跨租户 `client_id`/`ticket_id` 返回 200 空集或 400 的问题，统一 404 且创建工单校验客户/案件本租户归属。验证：新增 `tests/unit/test_r4_tenant_isolation.py` **7 passed**（覆盖模型 29 表断言、双向跨租户案件/成员/文档/CRM 0 绕过、复合唯一、钩子直连过滤、租户头越权与超管 impersonate、停用恢复、配额、配置覆盖与签章生效、对象前缀与伪造拦截），全量单测 **257 passed（覆盖率 82.56%）**、PG16 集成测试 **9 passed**、Playwright E2E **6 passed**、`ruff check/format` 通过。仍待生产窗口备份与发布验收后改标 `[x]`。

**R4 退出标准**：M4 达成——租户隔离测试通过；标准交付包可用（第二家 ≤1 人日）；压测基线达标；3 家试点运行；Go/No-Go 评审结论与推广手册定稿。

---

## 迁移映射：TODO_V2.0 未完成项去处

| V2.0 编号 | 原内容 | V3.0 承接 | 说明 |
|---|---|---|---|
| T-02（B） | CA 电子签章接入 | R2-11 | 降级标注已上线；接入按合同 |
| T-09 | staging 环境 | R1-01 | 复用 2C2G |
| T-11 | 密钥与 SSH 加固 | R2-12 | 补轮换演练与基线检查 |
| T-14 | 涉密私有模型 | R2-10 | 先评审后实施 |
| T-15（剩余） | 生产种子/向量/复核/抽查 | R1-03/04/05/06 | 本地隔离库已用硅基流动 bge-m3 真实向量完成种子与 verify_rollout 20/20 通过；待生产策略拍板、生产导入与人工复核签字 |
| T-18（剩余） | 真实案例 ≥300 + 双标 | R2-01/02 | 先 100 条试点再扩 300 |
| T-19 | 回归门禁进 CI | R2-03 | 需正式复核集与 CI 可用 |
| T-20 | 线上漂移监测 | R3-07 | 与成本看板同批 |
| T-21（代码完成） | 前端 E2E | R3-05 | Playwright 6 条本地通过 + CI e2e job |
| T-22（剩余） | httpOnly Cookie/BFF | R2-05 | 轮换/复用检测已完成 |
| T-23 | MFA 与密码策略 | R2-04 | TOTP |
| T-24（剩余） | 成本看板/网关告警完善 | R3-07 | 预算护栏/缓存已有 |
| T-26（剩余） | WORM/外部锚定/归档 | R2-06 | 导出签名已有 |
| T-27（剩余） | PIPIA/演练/销毁 | R2-07 | 个保接口已有 |
| T-28（剩余） | 文书版本与 diff | R3-01 | MinIO 加密上传下载已有 |
| T-29（剩余） | 退款/关单/对账/发票信息 | R2-08 | Decimal 已完成 |
| T-30 | OTel 与日志治理 | R3-06 | — |
| T-31 | 成本看板 | R3-07 | — |
| T-32 | 文书工作台 | R3-01 | — |
| T-33 | 上传-识别-入卷闭环 | R3-02 | — |
| T-34 | 通知中心 | R3-03 | — |
| T-35（代码完成） | 前端健壮性与可访问性 | R3-05 | ErrorBoundary/GET重试/Header与焦点标签修复 |
| T-36 | 知识/模板管理界面 | 已完成（T-16） | 生产待部署（R1-05） |
| T-37（代码完成） | 多租户与组织架构 | R4-01 | `tenant_id` 强制过滤/对象前缀/租户后台与配额覆盖已就绪，待生产窗口升级 |
| T-38 | 客户门户 | R3-04 | MVP |
| T-39 | K8s 清单验证 | R4-07 | 本地静态校验脚本与探针/PDB 缺口补齐完成；测试集群 apply 与推广评审仍依赖外部集群，不假完成 |
| T-40 | 容量与性能压测 | R4-03 | 本机 HTTP/DB 基线、限流/队列验证与云知声真实模型并发/队列压测已归档；D0-08 已补 `load_test_r4.py --mode pipeline` 并完成本机 4C8G 限容器 concurrency 2/4/8 真实 LLM 预校准（`quality/reports/pipeline_load_precalib_20261229.json/.md`，明确标注“本机 4C8G 限容器模拟，非正式生产验收”），正式 Linux 4C8G 目标机整案验收仍待外部窗口与 EXT 解锁 |
| T-41 | 本地/生产配置一致性 | R1-11 | R4 增补连接池/Celery 预取/真实 Redis（`TEST_USE_FAKE_REDIS=0`）参数模板化 |
| T-42 | 律师使用手册与培训 | R4-04 | 三角色手册/考核题/陪跑与运营模板完成；培训实操与考核签字待外部 |
| T-43 | 事故复盘与演练机制 | R1-09 | 模板+季度计划 |

---

## 里程碑验收（V3.0）

- [ ] **M1 R1 完成（W2）**：生产知识库/运营上线；staging；异地备份与恢复演练；CI 门禁；发布/回滚演练通过
- [ ] **M2 R2 完成（W6）**：100 条真实试评（双标一致率达标）接门禁；MFA/Cookie；审计锚定+PIPIA；支付闭环；私有模型/CA 决策落地
- [ ] **M3 R3 完成（W10）**：文书工作台/上传入卷/通知/客户门户上线；E2E ≥5 条；OTel/漂移/成本看板
- [ ] **M4 R4 完成（W16）**：渐进租户化与隔离测试；标准交付包（开通 ≤1 人日）；压测达标；3 家试点；Go/No-Go 评审
- [ ] **V3.0 最终验收**：指标表达标；无未关闭 P0；推广手册、合规包、培训包、运营报告交付

---

## 推进节奏与会议机制

- **每日站会（10 分钟）**：昨日完成 / 今日计划 / 阻塞（尤其外部依赖）。
- **每周五评审**：对照本清单更新状态 `[ ]/[~]/[x]/[!]`，演示可运行结果，登记风险与决策。
- **每 Release 结束**：召开验收会，更新 `SPEC_V3.0.md` 证据段落与 README 进度，出具验收纪要。
- **ICP（变更审批）**：任何超出本清单的新需求进入待办池，不打断当前 Release；紧急修复走热修并补测试。
- **完成定义（DoD）**：代码 + 单测/集成测试 + 可复现验收步骤 + 文档更新 + （涉及生产）部署验证与回滚说明，缺一不标 `[x]`。

---

## 附：数字员工专项（专家团把关，见 `PLAN_DIGITAL_STAFF.md`）

> 状态：**有条件通过，仅内部辅助 D1–D3**；对外客户侧与 2D 数字人壳 D4 暂缓另行评审。不得挤占 R1/R2 主线。
>
> **2026-12-28 D1 后端进展**：已落地 `backend/app/digital_staff/`（3 角色注册表、白名单/禁止终态节点校验、受控工作流）、`backend/app/api/v1/digital_staff.py`（角色列表/会话/对话/人工接管）、迁移 `0008_digital_staff`、RBAC 权限 `digital_staff:use`、全局开关 `DIGITAL_STAFF_ENABLED`；强制转人工（关键词/强制人工/利冲/模型降级/检索空/引用违规/高风险）与审计留痕已覆盖；单测 5 条通过（含越权/转人工/会话）。D2 前端已完成代码：`frontend/src/digital-staff.tsx`（角色卡/职责边界/会话对话/引用与免责声明/转人工/会话记录）+ 受角色导航入口 `/digital-staff`；`npm run build` 通过（E2E 待接入）。D3 评测门禁已完成：`quality/eval_set/digital_staff_v1.jsonl`（13 条合成用例含 3 条注入）+ `quality/run_eval_digital_staff.py`（确定性路由离线门禁）；服务层新增提示注入前置拦截（先于 Agent 调用转人工）；本地实测 13/13：升级召回 100%、注入拦截 100%、意外升级 0、免责声明 100%、PII/承诺 0、溯源 100%，**RESULT: PASS**（G2 离线门槛；正式门禁需真实 LLM + 律师复核集）。全量单测 **223 passed**。

| ID | 任务 | 优先级 | 估算 | 验收/门禁 |
|---|---|---|---|---|
> **2026-12-28 加固增量（本地未提交、未部署）**：上述离线报告曾把 `mode: on` 用于确定性 mock 路由，现已将报告标签改为 `deterministic_mock`（最新 `quality/reports/eval_digital_staff_20261228_100125.md`，仍 13/13 PASS）。本轮新增：① 角色独立开关 `DIGITAL_STAFF_INTAKE/CONTRACT_REVIEW/LABOR_ENABLED`；② 3 个角色 prompt 正式登记至 `PROMPT_MANIFEST` 并通过线程隔离注入底层 Agent 调用（`model_meta` 记录 role_prompt_id/version 与组合 system sha256）；③ 每个角色以 QAGate 内部辅助档案收尾（G9/G10 非交付项显式标记不适用，不冒充完整交付门禁），门禁失败丢弃候选答复转人工；④ 消息正文/结果/引用、待办原因和处理结论加密落库；⑤ `request_id` 会话级幂等；⑥ 迁移 `0009` 与独立 `DigitalStaffHandoff` 表——自动升级和手动接管均生成律师待办，合并进 `/workbench/queue`（不伪造 `LawyerDeskAgent` checkpoint），具该案终审权律师可在 `/digital-staff` 查看上下文并结案，前端 API 闭环单测已覆盖。剩余缺口：Playwright 浏览器 E2E、真实 LLM 评测、角色知识 scope 在 RAG 查询层的硬过滤、D-05 真人试点与第 8 节签字。

| D-01 | 后端 `digital_staff` 注册表 + 3 角色配置（接案分诊/合同审查/劳动争议）+ 白名单/敏感度/升级规则 | P1（R3 并行） | 3d | 角色可独立 feature flag；越权/白名单单测；prompt_registry 登记 |
| D-02 | 受控 API：角色列表/会话/对话任务/人工接管；只走现有 Agent/QAGate；会话与模型元数据审计 | P1 | 4d | 禁止调用 Delivery/签章/知识发布；强制人工召回 100%；幂等/注入/限流/预算测试 |
| D-03 | 前端角色工作台（角色卡/职责边界/AI 标识/引用/接管/会话记录） | P1 | 5d | E2E：角色→对话→引用→转人工→律师待审；错误边界 |
| D-04 | 角色评测集（合成 + 红队；真实集到位后纳入）与 G2 报告 | P1 | 3d | 引用 100%、高风险漏判 0、幻觉≤0.5%、注入 100%、转人工召回 100% |
| D-05 | D3 内部试点（3 名律师/助理，3 角色各 ≥7 任务）与 Go/No-Go | P1 | 3d | 满意度 ≥4/5；0 P0；报告归档 |
| D-06 | D4 评审：客户侧引导 + 2D 数字人壳（另行评审，不排期） | P2（暂缓） | — | 需 G3 + PIPIA 更新 + 合规/法务/主任签字 + 资源评估 |

