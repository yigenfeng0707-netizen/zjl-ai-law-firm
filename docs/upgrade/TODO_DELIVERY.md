# 紫荆莲AI律所 · 生产交付收口 TODO 清单（TODO Delivery）

> **配套规格**：`docs/upgrade/SPEC_DELIVERY.md`（铁律、DoD-8、DS-01~08 条款、G0~G4 门禁与 16 项移交包均以此为准）
> **关联路线**：`docs/upgrade/TODO_V3.0.md`（V3.0 16 周功能演进台账；本清单负责把其中“代码完成/本机通过”的条目收口为“生产/客户可交付验收”）
> **基线**：commit `8fc52c8`（2026-12-29 复核：CI 6/6 绿，285 单测通过，覆盖率 82%，真实 LLM+bge-m3 本机隔离全链路已通）

## 执行铁规（违反即回退状态）

1. **状态列约定**：`[ ]` 未开始/可本机执行；`[~]` 执行中；`[!]` 阻塞于外部依赖（EXT 解锁物未到位）；`[x]` 已按 DoD-8 完整验收。
2. **不假完成**：任何依赖 EXT 的任务，在外部解锁物/人工签字件未归档前**只能标 `[ ]` 或 `[!]`，严禁标 `[x]`**。不得以“本机跑通”“Mock 通过”“接口返回 200 但门户无文书”冒充生产交付完成。
3. **证据落盘**：每个任务标 `[x]` 时，必须把该任务对应的证据文件路径补写进备注或验收记录；报告必须含 commit SHA、执行环境（staging / prod / 形态 A 客户主机）、执行时间与退出码，且不含密钥。
4. **CI 绑定**：代码类任务推送后必须以精确 commit SHA 确认远端 CI 6 job（`lint`、`unit-test`、`security-scan`、`integration-test`、`build`、`e2e`）全部 `success`。
5. **环境安全**：本机验证只用自建临时容器并在结束后销毁；不触碰生产与客户已有容器/数据卷；远程脚本未设显式环境确认变量禁止执行到生产。

---

## 外部依赖解锁台账（EXT）

以下 EXT 项全部保持未勾 `[x]`，直到“解锁验收证据”归档。它们本身不是研发代码任务，而是**责任人签字/账号/资金/授权动作**；技术负责人不得代签。

| 解锁编号 | 外部依赖事项 | 责任方（角色） | 解锁验收证据（归档后方可解锁依赖任务） | 逾期未解锁的降级方案 |
|---|---|---|---|---|
| EXT-01 | 生产升级 4C8G 预算与维护窗口；旧 2C2G 改 staging 的 SSH/实例权限 | 老板/财务 + 运维 | 云控制台规格变更单或审批记录（截图脱敏）+ 停机窗口公告/时段确认 | 在既有机器限额优化并书面风险接受；或先用独立同构 Linux 4C8G 测试机完成 staging 演练 |
| EXT-02 | 知识发布策略拍板：官方源 `published`、北大法宝源保守全部 `draft` | 业务负责人 + 律所主任 | 签字《知识发布策略确认书》（扫描件/PDF 存交付档案） | 默认执行最保守口径（官方 published / 法宝 draft），未经拍板不放宽法宝源 |
| EXT-03 | 生产模型与向量账号、有效 key、余额与模型白名单确认 | 账号管理员 + 财务 | ① 生产拟用 key 的 `/models` 可达证明；② 指定 LOW/MID/HIGH 与 `BAAI/bge-m3` 各 1 次真实 HTTP 200 响应记录（key 打码）；③ 排除欠费/401 端点确认 | 仅启用已验证可用的云知声自研模型（`u2-flash`/`u2-med`/`u2`）+ 硅基流动 `bge-m3`；涉密模型未部署维持拒绝 |
| EXT-04 | 异地备份对象存储（S3/OSS + rclone 凭据）与审计锚定外置目录 | 运维 + 账号管理员 | 独立 bucket 创建成功、rclone 从生产/staging 主机上传测试文件成功且与应用主机不同故障域；锚定外置目录可写 | 按 V3.0 降级方案加密 rsync 到第二台物理机/第二机房 + 月度离线磁盘（需签字确认拓扑） |
| EXT-05 | GitHub `master` 分支保护（强制 6 项检查）与仓库 admin 权限 | 仓库管理员 | 分支保护配置导出 JSON（含 6 个 required context 名称）+ 测试分支故意失败 PR 被阻断记录（**2026-12-29 已归档解锁**：`quality/reports/github_branch_protection.json`、`github_branch_protection_probe.json`、`github_branch_protection_d1_05_report.md`） | 自托管 runner 执行 `ops/ci/gate.sh` 作为发布硬门禁（`deploy` 脚本强制校验门禁记录） |
| EXT-06 | 100 条真实案例数据来源授权、脱敏复核第二人及 ≥2 名执业律师双标工时 | 律所主任 + 牵头律师 | 数据使用与脱敏授权书 + 参与律师姓名/执业证号（内部存档）与标注排期表 | 保持“机器预标/合成集”口径，所有对外材料明示真实法律准确率评测进行中，严禁对外宣传达标 |
| EXT-07 | staging/生产 HTTPS 域名证书有效、DNS 与反向代理就绪；法务合规评审人 | 运维 + 法务负责人 | 证书链与有效期检测输出（`openssl s_client` 或 HTTPS 检查截图）、法务确认参与评审的时间与签署方式 | 内网/IP+自签仅限隔离测试环境联调（不作为公网客户正式验收） |
| EXT-08 | 三项商业决策：私有模型硬件预算、CA 电子签章合同、支付宝退款权限审核 | 老板/商务 + 财务 | 三项各自的《决策纪要》：要么批准方案+预算，要么签字确认维持既定保守降级 | 默认走保守降级并写进合同：涉密拒公域、样章 `legal_effect=false`、退款改人工线下+工单登记 |
| EXT-09 | 2–3 家种子律所名单、试点协议与培训学员/场地时间 | 商务/运营负责人 | 试点意向书或试用协议（可脱敏版）、种子所对接人名单与培训日程确认 | 先用第二/第三租户内部模拟演练替代试点记录（明确标注“内部模拟”，不冒充真实客户试点） |

---

## Wave 0 —— 本机立即可做（不依赖任何 EXT，冲刺 G0）

| 状态 | ID | 优先级 | 任务（SPEC 条款） | 内部依赖 | 机器验收硬指标 | 证据归档与签字 | 估算 | V3.0 映射 |
|---|---|---|---|---|---|---|---|---|
| `[x]` | D0-01 | **P0** | **终结双轨交付：终稿哈希唯一真源与 `/approve` 版本绑定**（DS-01）。打通编排草稿/终稿与 `DocumentWorkspace`；`ApproveRequest` 增 `expected_content_sha256`（`ENV=production` 且 `approved` 时必填）；哈希不符抛 `DomainError("FINAL_HASH_MISMATCH")`（补主异常处理器 HTTP 409 映射）并写审计、不 resume；`DeliveryAgent` 交付锁定终稿并回填 `content_sha256`/`doc_version_id`，保证交付记录与 `DocumentWorkspace` 同步 finalized | 无 | 单测/集成测试全过 DS-01 断言 1、2、4、5、6、7、8：① 审后改稿再带旧哈希 approve → HTTP 409 且 0 个 `delivery_id`、LangGraph 未 resume；② 正常 approve 后 `Delivery` 内容 sha256 == `final_content_sha256` == `DocumentWorkspace.content_sha256`；③ `gate.passed=false` 不产 `delivery_id`；④ `verify_chain` 为 True。`ruff` 与全量单测（覆盖率 ≥70%）通过 | `quality/reports/ds01_hash_binding_unit.md`（含命令、commit SHA 与测试统计）；代码类，无需外部签字 | 2.0d | 铁律⑤强化、R3-01 |
| `[x]` | D0-02 | **P0** | **补齐“编排 approve → DeliveryAgent → 客户门户可见”端到端自动化测试**（DS-01）。在集成测试或 E2E 层新增贯通用例（测试环境可显式 mock LLM，但断言全部来自真实 DB/HTTP/门户链路），把原先 A 轨、B 轨各自测试合并为同一链路断言 | D0-01 | 断言：① HTTP approve 200 返回 `delivered=true`、`delivery_id` 非空；② `Case.status=="delivered"` 且 `agents_done` 含交付后全部节点；③ 客户角色账号请求门户文书接口 200，正文 sha256 == `final_content_sha256`；④ 另一客户账号访问同一文书 403 或 404；⑤ 篡改工作稿后哈希失配，门户拒绝返回 | `tests/e2e/` 或 `tests/integration/` 对应测试文件 + 运行日志 JSON 归档 `quality/reports/ds01_e2e_evidence.json` | 1.0d | R3-01、R3-04、R3-05 |
| `[x]` | D0-03 | **P1** | **配置模板与生产基线对齐（R1-11）**（DS-03）。`.env.example` 补齐缺失的 `CELERY_PREFETCH_MULTIPLIER`；把过时示例默认（`glm-4-flash`/`glm-4-air`/`glm-4-plus`、`embedding-3` 及注释里的 antdigital 402 地址）更新为当前验证过的中性可用基线或云知声/硅基流动示例，不填任何真实 key；同步核查 `ops/deploy/env.tenant.example` | 无 | 新增单测：① `Settings.model_fields` 全部字段对应环境变量名在 `.env.example` 中存在（100%）；② `.env.example` 字符串不包含 `antdigital` 生产兜底默认与已验证 401 的 `minekuai` 域名；③ 模板内所有 `*_KEY` 值均为空或占位说明 | `tests/unit/` 配置一致性测试 + `quality/reports/env_template_check.json` | 0.5d | R1-11 |
| `[x]` | D0-04 | **P1** | **模型预算护栏 fail-closed 开关与兜底链安全测试**（DS-03）。`Settings` 新增 `llm_budget_fail_closed: bool = False`（`LLM_BUDGET_FAIL_CLOSED`）；Redis 读取预算异常时，开关为 True 抛 `DomainError(code="LLM_BUDGET_UNAVAILABLE")`，False 记录 warning 放行；补充文档说明生产建议 True 与非零 `LLM_DAILY_TOKEN_BUDGET` | 无 | 单测 3 场景：① Redis 正常且超限抛 `LLM_BUDGET_EXCEEDED`；② Redis 抛异常且 fail-closed=True 时拒绝且未调用 HTTP 客户端（用 mock client 计数 0 次）；③ fail-closed=False 时放行并记录告警；断言 SECRET 敏感度下 fallback 配置不指向公域（既有行为回归） | 单测通过日志 + commit SHA | 0.5d | SEC-04、R3-07 |
| `[x]` | D0-05 | **P1** | **仓库密钥与交付包卫生审计（R1-11 收尾）** | 无 | ① `git ls-files` 列表中无任何 `.env`（仅允许 `.env.example` 类模板）；② 用正则（`sk-[A-Za-z0-9]{16,}`、`pk-[a-f0-9]{20,}`）扫描所有被 Git 跟踪文件，0 匹配真实密钥（测试占位符白名单需注明）；③ `python scripts/build_delivery_bundle.py` 产出的包复查不含 `.env*`（仅模板除外） | `quality/reports/repo_secret_hygiene_<date>.json` | 0.5d | R1-11 |
| `[x]` | D0-06 | **P0** | **发布与回滚脚本加固及沙箱测试**（DS-05）。① `rollback_prod.sh` 同时恢复并等待 `api worker beat` healthy；② 默认不再 `rm -rf "$SNAP"`，仅显式 `--prune-snapshot` 才清理；③ `deploy_prod.sh` 与 `rollback_prod.sh` 增加显式目标环境确认（操作默认生产 host 必须 `CONFIRM_TARGET_ENV=prod`，操作 staging 必须 `CONFIRM_TARGET_ENV=staging`，否则 `exit 1`）；④ 非紧急禁止 `SKIP_TESTS=1`/`SKIP_BACKUP=1`（需 `EMERGENCY_CHANGE_ID` 才允许并打印警告） | 无 | 用本地 mock `ssh`/`docker`/`curl` 的 bash 沙箱测试脚本验证：① 未设确认变量时脚本立即非 0 退出且 0 次 ssh 调用；② 回滚沙箱日志包含 `beat` 重启且快照目录保留；③ `shellcheck`（若本机无则经 CI 或 WSL 容器执行）0 error；④ 脚本逻辑中不含数据库自动 `alembic downgrade` | `tests/` 或 `quality/reports/release_rollback_script_sandbox.json`（含沙箱测试断言结果） | 1.0d | R1-02、OPS-02 |
| `[x]` | D0-07 | **P1** | **离线审计锚定无库验签回归 + 建立 `ops/postmortems/` 模板**（DS-04、DS-05）。核实并在干净隔离目录（不连任何业务 DB）跑通 `python -m backend.app.audit.anchor verify <file>` 无 `--db-check` 路径；新建 `ops/postmortems/TEMPLATE.md`（字段：事件 ID/等级/时间线/影响面/根因/恢复动作/改进项 owner 与截止日/复盘签字） | 无 | 脚本化断言：① 正常锚定文件离线 `verify` 退出码 0 且 stdout JSON `valid=true`；② 篡改 `anchor_sha256` 或签名 1 个字符后退出码非 0（实测退出码 1）；③ `ops/postmortems/TEMPLATE.md` 存在且含上述必备字段；④ `python -m backend.app.audit.anchor create` 在审计链完整测试库退出码 0 | `tests/unit/` 补充离线验签测试 + `quality/reports/anchor_offline_verify.json` | 0.5d | R1-09、R2-06 |
| `[x]` | D0-08 | **P1** | **4C8G 限资源预校准与整案排队压测脚本扩展（R4-03 预研）**（DS-07）。扩展 `scripts/load_test_r4.py`（增 `--mode pipeline` 或子参数，复用 HTTP `/workbench/cases/start` 投递合成 `internal` 案件并统计队列/耗时，绝不直插生产库）；在本机 Docker 限制 4 核 8G 的临时环境实测 worker concurrency 2/4/8 三档（模型 LOW=`u2-flash`、MID=`u2-med`、HIGH=`u2`） | D1-03 不依赖（用本地已验证可用的云知声 key） | 压测脚本可复现执行并输出 JSON：每档记录投递数、到达 `lawyer_desk` 成功数（成功率）、入队到终审暂停 P50/P95、HTTP 429 计数与占比、队列峰值长度与清空时间；报告明确标注“本机 4C8G 限容器模拟，非正式生产验收” | `quality/reports/pipeline_load_precalib_<date>.json` 与 `.md` | 1.5d | R4-03 |

#### Wave 0 已验收任务（D0-01~D0-08）证据、commit 与 CI 绑定验收记录

- **代码提交 C1**：`034d2967a86ee8eed594533ebeb8f7761895a227`（已推送 `origin/master`，CI run [`52446447476`](https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52446447476) 6 项检查 `lint`/`unit-test`/`security-scan`/`integration-test`/`build`/`e2e` 全部 `success`）。
- **代码与证据提交 C2**：`89ada7eb0f66b57bf09d5fda9ec80ce2efed9cdf`（已推送 `origin/master`，CI run [`52448504650`](https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52448504650) 6 项检查全部 `success`；C2 本地全量单测 306 passed、覆盖率 84.09%、ruff 全过、ShellCheck v0.10.0 `-e SC2029` 退出码 0）。
- **D0-08 提交链（如实披露，不隐去中间红灯）**：压测脚本与 `task_id` 功能代码在 `6bbdccb073802fb47807fa5ab0bd68d96fd61792` 落盘并挂载运行（该 SHA 开测时 tracked 工作区干净，实测 JSON `commit_sha` 即此值；其自身 CI run `52450884479` 中 unit-test 因新测试文件含字面量 `sk-ABCDEFGH...` 触发 D0-05 密钥卫生正则失败、e2e 出现 1 例下载超时）。修正测试字面量为运行时拼接后的提交 `592ac173008e5ec879b5855f968d694fb69d0b0f`（与 `6bbdccb` 的 `backend/`、`scripts/` 目录 `git diff` 为空，代码逐字节一致）CI run [`52451620078`](https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52451620078) **6/6 全绿**；实测证据 JSON/MD 与 Markdown 模板微调、SOP 同步提交于 `bee65aa9613d778bd5f510076df27090160123e9`，CI run [`52454861514`](https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52454861514) **6/6 全绿**（本地全量 311 passed、覆盖率 84.08%、ruff 全过）。压测结束后临时容器 `down -v` 全部清理（`remaining_containers=0`）、临时目录删除、报告 0 密钥泄漏。
- **CI 稳定性修复（e2e 下载偶发超时，对应 D0-08 中披露的 `Page.expect_download: Timeout` flake）**：`frontend/src/api.ts` `downloadFile` 修复同步 `URL.revokeObjectURL` 导致浏览器尚未开始下载即丢失 blob 数据源的问题（改为 60s 延迟回收；`Content-Disposition` 解析兼容大小写 `filename*=UTF-8''` 与普通 `filename=`；接口失败透传 `detail` 错误信息）。`tests/e2e/test_main_flows_e2e.py` 新增 `expect_download_ok` 助手（45s 超时、校验 `failure()==None` 与文件非空、超时输出 alert/console/pageerror 诊断）与 `test_07_download_disposition_variants_and_error_surface`（覆盖 disposition 变体解析与 503 错误提示）。代码 commit `7b43b60`（PR #6）；本机 e2e 7 passed（58.60s），`npm run lint` 0 errors，ruff 通过。

| 任务 | 代码/测试所在 commit SHA | 绑定全绿 CI run | 已归档证据文件（均在 `quality/reports/`，随 C2 commit `89ada7eb0f66b57bf09d5fda9ec80ce2efed9cdf` 入库） | 验收结论 |
|---|---|---|---|---|
| D0-01 | `034d2967a86ee8eed594533ebeb8f7761895a227` | `52446447476`（另 C2 `52448504650` 复验全绿） | `ds01_hash_binding_unit.md`；测试 `tests/unit/test_ds01_delivery_binding.py` | DS-01 断言全过；终审哈希失配 HTTP 409、不 resume、0 交付；正常 approve 门户哈希与终稿 sha256 一致；`verify_chain=True` |
| D0-02 | `034d2967a86ee8eed594533ebeb8f7761895a227` | `52446447476`（另 C2 `52448504650` 复验全绿） | `ds01_e2e_evidence.json`；`docs/upgrade/DS-01-report.md` | HTTP approve → `DeliveryAgent` → 门户可见端到端贯通；跨客户 403/404、篡改拒返均通过 |
| D0-03 | `89ada7eb0f66b57bf09d5fda9ec80ce2efed9cdf` | `52448504650` | `env_template_check.json`（verdict=PASS）；`d03_d04_unit_test_run.md` | `Settings` 字段环境变量 100% 覆盖、无失效端点/域名、`*_KEY` 无真实密钥；`ops/deploy/env.tenant.example` 同步 |
| D0-04 | `89ada7eb0f66b57bf09d5fda9ec80ce2efed9cdf` | `52448504650` | `d03_d04_unit_test_run.md`（5 passed 日志，含 SECRET 兜底不指公域回归） | 超限拒绝、fail-closed 拒绝且 0 HTTP、fail-open 告警放行三场景与 SECRET 回归全过 |
| D0-05 | `89ada7eb0f66b57bf09d5fda9ec80ce2efed9cdf` | `52448504650` | `repo_secret_hygiene_20261229.json`（verdict=PASS） | Git 跟踪文件无 `.env`、密钥正则 0 匹配、交付包仅放行 `.env.example` 且包内复查无 `.env` |
| D0-06 | `89ada7eb0f66b57bf09d5fda9ec80ce2efed9cdf` | `52448504650` | `release_rollback_script_sandbox.json`（verdict=PASS）；`tests/unit/test_d06_release_sandbox.py` | 未确认环境 0 次 ssh 即非 0 退出；rollback 恢复 `api worker beat` healthy 且默认保留快照；无 DB downgrade；ShellCheck exit 0 |
| D0-07 | `89ada7eb0f66b57bf09d5fda9ec80ce2efed9cdf` | `52448504650` | `anchor_offline_verify.json`（verdict=PASS）；`ops/postmortems/TEMPLATE.md`；`tests/unit/test_d05_d07_hygiene_anchor.py` | 干净隔离目录无 `--db-check` 离线验签退出码 0 且 `valid=true`；篡改后退出码 1；`create` 退出码 0；复盘模板必备字段齐全 |
| D0-08 | 实测开测 commit `6bbdccb073802fb47807fa5ab0bd68d96fd61792`；同代码全绿 commit `592ac173008e5ec879b5855f968d694fb69d0b0f`；证据 commit `bee65aa9613d778bd5f510076df27090160123e9` | `52451620078`（6/6 绿）与 `52454861514`（6/6 绿） | `pipeline_load_precalib_20261229.json` 与 `.md`；`tests/unit/test_load_test_pipeline.py`；`docs/ops/DELIVERY_SOP.md` 8.2 节 | 4C8G（实测 4.0 CPU / 8192 MiB，5 容器全含）临时隔离 Docker 栈，LOW=`u2-flash`/MID=`u2-med`/HIGH=`u2`；HTTP 投递 concurrency 2/4/8 每档 8 案：到达 lawyer_desk 7/8、5/8、4/8（成功率 87.5%/62.5%/50.0%，与 PG `LawyerDeskAgent` 成功案件数一致），入队到暂停 P50/P95 为 346.56/501.23s、213.65/255.82s、109.06/165.18s（仅到达样本），API HTTP 429=0、模型网关 HTTP 429=0、LLM mock=0；队列 LLEN 峰值 6/4/0（`unacked` 峰值 2/4/8），清空时间 369.95/163.81/1.01s；报告显著标注“本机 4C8G 限容器模拟，非正式生产验收”，临时环境已销毁 |

---

## Wave 1 —— 外部解锁与拍板（全部未到位前标 `[!]`，不得勾 `[x]`）

| 状态 | ID | 优先级 | 任务（SPEC 条款） | 外部依赖 | 解锁与验收硬指标 | 证据归档 | 估算 | V3.0 映射 |
|---|---|---|---|---|---|---|---|---|
| `[!]` | D1-01 | **P0** | 生产 4C8G 升级与维护窗口审批（DS-05） | EXT-01 | EXT-01 证据齐全；旧 2C2G 机确认可作 staging 且已确认其与生产资源解耦方案 | `quality/reports/ext01_capacity_window.md`（附审批单索引） | 0.2d 协调 | R1-01 |
| `[!]` | D1-02 | **P0** | 知识发布策略正式拍板（DS-02） | EXT-02 | 签字版《知识发布策略确认书》明确“官方 published + 法宝 draft（或逐条复核后发布）”，无歧义 | 签字 PDF 归档 `deliverables/` 并在任务备注登记路径 | 0.2d 协调 | R1-03 |
| `[!]` | D1-03 | **P0** | 生产模型与 Embedding 账号额度/白名单核验（DS-02、DS-03） | EXT-03 | 真实探测脚本输出：拟用 LOW/MID/HIGH/EMBED 模型全部 HTTP 200；探测 JSON 输出写 `mock=false`；报告确认生产配置不会包含 401/402/欠费 403 端点 | `quality/reports/prod_llm_key_probe_<date>.json`（key 全打码）；2027-01-01 已产出三份探测报告（技术探测完成，待 EXT-03 签字，见下方进展说明） | 0.5d | R1-04、R4-03 |
| `[!]` | D1-04 | **P0** | 异地备份与审计锚定外置存储开通（DS-04、DS-05） | EXT-04 | rclone 测试上传下载远端文件 SHA256 一致；外置锚定目录与生产 DB 不在同一单机故障域 | `quality/reports/ext04_remote_storage_probe.md` | 0.5d | R1-07、R2-06 |
| `[x]` | D1-05 | **P0** | GitHub `master` 分支保护强制 CI 6 项检查（DS-05 / OPS-04） | EXT-05（已解锁） | `gh api repos/<owner>/<repo>/branches/master/protection` 返回 JSON 显示 `required_status_checks.strict=true` 且 contexts 覆盖 `lint`、`unit-test`、`security-scan`、`integration-test`、`build`、`e2e`；在独立测试分支构造失败提交，验证 PR 合并按钮/merge API 被阻断（测试完删除测试分支） | `quality/reports/github_branch_protection.json` + 阻断截图/接口日志 | 0.5d | R1-08 |
| `[!]` | D1-06 | **P0** | 真实案例来源授权与双标律师排期（DS-06） | EXT-06 | 数据授权书、匿名化第二复核人姓名/角色确认、≥2 名律师标注排期表三项齐全 | `quality/reports/ext06_data_auth_and_schedule.md`（敏感个人信息脱敏版入库） | 0.5d 协调 | R2-01、R2-02 |
| `[!]` | D1-07 | **P1** | HTTPS 证书域名核验与法务评审排期（DS-04、DS-08） | EXT-07 | staging 与生产域名 HTTPS 握手通过、证书有效期剩余 >30 天；法务确认 PIPIA/合同/隐私政策/培训合规包评审时间 | `quality/reports/https_cert_check.json` + 法务排期确认记录 | 0.3d | R2-05、R2-07、R4-04 |
| `[!]` | D1-08 | **P1** | 私有模型 / CA 签章 / 支付宝退款权限三项商业决策（DS-04、DS-08） | EXT-08 | 三份《决策纪要》各自明确“批准建设（附预算与计划）”或“书面确认降级”；若降级，产品文案核对与降级方案一致（无私有模型不宣称涉密可用公域替代，无 CA 不宣称签章法律效力，无退款接口不宣称自动退款） | 三份签字纪要扫描件归档路径登记 | 0.5d 协调 | R2-08、R2-10、R2-11 |

#### Wave 1 已验收任务（D1-05）证据、commit 与 CI 绑定验收记录

- **执行环境**：GitHub 云端仓库 `yigenfeng0707-netizen/zjl-ai-law-firm`（非 staging / 非生产主机），本机 `gh` CLI（仓库 admin 账号）+ REST API，执行时间 2026-12-29 15:05–15:20 UTC（北京时间 23:05–23:20）。
- **配置结果**：`required_status_checks.strict=true`，6 个 required contexts（`lint`/`unit-test`/`security-scan`/`integration-test`/`build`/`e2e`，app_id 15368），`enforce_admins=true`（变更前 `strict=false`、`enforce_admins=false`），`allow_force_pushes=false`、`allow_deletions=false`。
- **负向验证（正式）**：PR #2（测试分支 `test/d1-05-protection-block-verify`，commit `31dbadcd4aeafa775d43f2bbb2838cd608ab4264`，故意 `lint` 失败）CI run `52549360667` 结论 `failure`；merge API 两阶段均 HTTP **405**（`6 of 6 required status checks have not succeeded: 5 expected.`；`Required status check "lint" is failing.`，`mergeable_state=blocked`）；PR `closed` 且 `merged=false`；测试分支已删除（DELETE 204 / 回查 404）。
- **事故如实披露与回滚**：首次探测 PR #1（commit `87755e3b31dba465a59624504e483423bf927d06`）发生在 `enforce_admins=false` 期间，管理员账号经 merge API 返回 200 于 `2026-12-29T15:09:56Z` 误合入 `master`（仅新增 1 行探测文件 `backend/_d105_protection_probe.py`，未触发任何生产部署）；随即开启 `enforce_admins=true`，经分支 `fix/revert-d105-probe`（commit `0f88ad811b8a90c5da2c3505240b4dfebd97100b`）发起 PR #3，CI run [`52549713302`](https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52549713302) 5 项 `success` + `build` `skipped`（PR 事件按 CI 配置跳过，skipped 必要检查视为满足），`mergeStateStatus=CLEAN`，于 `2026-12-29T15:20:08Z` 合并为 `714344121c8d1c7ea684e3a8b0b4a1f77074b60e`，分支已删除；合并后 `master` 树中探测文件计数 **0**（未强推改写历史）。
- **证据归档**：`quality/reports/github_branch_protection.json`（验收后实时配置导出）、`github_branch_protection_before_d1_05.json`、`github_branch_protection_probe.json`（`negative_pr_verified.passed=true`）、`github_branch_protection_api_log.json`、`github_branch_protection_d1_05_report.md`。
- **证据入库与 CI 绑定**：证据与 TODO 更新 commit `d1c5e04`（PR #4，CI run `52551414269`：`lint`/`unit-test`/`security-scan`/`integration-test`/`e2e` 均 `success`、`build` 为 PR 事件 `skipped`），合并 commit `971979d`（`master` push CI run [`52552146113`](https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52552146113) 6 项 job 全部 `success`）；`master` push CI run `52551029958`（`7143441`）亦 `success`。
- **遗留边界**：阻断证据为 merge API 405 + `mergeable_state=blocked` 的接口级记录（未截浏览器 UI 截图）；`strict=true` 要求 PR 分支与 `master` 同步；`build` 在 PR 上为 `skipped`，若后续改 CI 触发条件须保持 6 个 required context 名称不变；自此 `master` 变更（含文档/证据）均须走 PR + 6 项检查通过。`G1` 仍为未通过（D1-01~04、06~08 未完成）。

#### Wave 1 进行中任务（D1-03）技术探测进展（EXT-03 仍待账号管理员 + 财务签字，状态保持 `[!]`）

- **探测脚本与单测**：`scripts/probe_prod_llm.py`（`--preset env|production-baseline`、`--require-200` 门禁退出码、`--out` 报告路径）；报告只写 key 的 sha256 前 12 位指纹，响应正文/错误片段统一脱敏，写盘前全文自检出现任一明文 key 即拒绝写盘；每条结果显式 `mock=false`。单测 `tests/unit/test_d1_03_llm_probe.py`（4 passed，覆盖脱敏、200 判定、退出码与基线目标）。
- **基线探测（PASS）**：`quality/reports/prod_llm_key_probe_baseline_20270101.json` — 生产拟用基线 云知声 `u2-flash`(LOW, 962.4ms) / `u2-med`(MID, 825.4ms) / `u2`(HIGH, 1018.0ms) + 硅基流动 `BAAI/bge-m3`(EMBED, 1024 维非零向量, 98.9ms) 全部真实 HTTP 200、`mock=false`、返回非空正文；`/models` 可达（云知声 44 个模型、硅基流动 92 个模型）。
- **当前本机 `.env` 探测（首轮 FAIL → 复测 PASS，如实披露）**：`prod_llm_key_probe_env_20270101.json` 首轮 MID（`discovery-api.intern-ai.org.cn` `deepseek-v4.1-flash-1017`）返回 HTTP 429 `rate_limit_exceeded`（`Channel rate limit reached for model`）；同配置约 4 分钟后复测 `prod_llm_key_probe_env_recheck_20270101.json` 四槽全部 200（`verdict=PASS`）。结论：该通道存在间歇性限流，不建议作为生产 MID 槽位；生产基线走云知声自研三档 + 硅基流动 `bge-m3`。
- **未完成（EXT-03 未解锁，D1-03 保持 `[!]`）**：① 账号管理员 + 财务确认生产拟用 key 的额度/计费白名单并签字；② 书面确认生产配置不含 401/402/欠费 403 端点（`antdigital`/`minekuai` 失效端点已在 D0-03 从 `.env.example` 移除）；③ 本次为 2027-01-01 06:40 UTC 在 commit `d5558f5` 上的"生产候选"外部 HTTPS 探测（仅外部调用，不写库、不部署），非生产主机实测；探测时脚本在工作区未提交，入库版仅经 `ruff format` 重排、无逻辑差异（单测 4 passed 复核）。
- **CI 绑定**：e2e 下载 flake 修复 commit `7b43b60` → PR #6（CI run `53102553210`：`lint`/`unit-test`/`security-scan`/`integration-test`/`e2e` 均 `success`，`build` 为 PR 事件 `skipped`）→ 合并 `f11e647`（`master` push CI run `53103000048` 6/6 `success`，ModelScope 部署 run `53103000013` `success`）。D1-03 探针脚本/单测/报告/TODO 更新 commit `0e9ea2c` + `11cb964`（PR #7，合并前同步 `master` 的 `6b35d2e`；CI run `53103106204` 5 项 `success` + `build` `skipped`）→ 合并 `9beb824`（`master` push CI run `53103513013` 6/6 `success`，ModelScope 部署 run `53103513046` `success`）。

---

## Wave 2 —— Staging 就绪与可回退演练（门禁 G2）

| 状态 | ID | 优先级 | 任务（SPEC 条款） | 内部 / 外部依赖 | 机器验收硬指标 | 证据归档 | 估算 | V3.0 映射 |
|---|---|---|---|---|---|---|---|---|
| `[ ]` | D2-01 | **P0** | staging 环境搭建与“四隔离 + 预算隔离”验收（§4.2） | D0-03、D1-01（或 EXT-01 的替代测试机） | ① staging `/api/v1/health` 200；② 环境配置审计脚本断言 staging 的 `DATABASE_URL`/`MINIO` bucket/支付商户配置与生产完全不同（不连生产 host/库名）；③ staging 内无生产客户真实数据（抽样查询确认只用合成/脱敏数据）；④ 冒烟脚本通过 | `quality/reports/staging_isolation_acceptance.json` | 1.5d | R1-01 |
| `[ ]` | D2-02 | **P0** | staging 发布 + 回滚实战演练（RTO ≤5 分钟） | D0-06、D2-01 | 在 staging 上：① 发布测试 commit 新版本并健康通过；② 执行 `rollback_prod.sh`（带 `CONFIRM_TARGET_ENV=staging`）回滚到上一快照；③ 从回滚命令启动到 `api`/`worker`/`beat` 全部 healthy 且首页与 `/api/v1/health` 200 的墙钟耗时 **≤300s**；④ 回滚后宿主机与镜像 git SHA 与目标快照一致，快照目录未被删 | `quality/reports/staging_rollback_drill_<date>.json`（精确到秒的时间戳日志） | 1.0d | R1-02 |
| `[ ]` | D2-03 | **P0** | 异地备份自动调度上线与连续 7 日校验 | D1-04、D2-01（或生产备份策略预部署） | ① cron/systemd timer 每日执行 `ops/backup/backup_prod.sh`（启用 `ZJL_BACKUP_REMOTE`）已配置并启用；② 连续 7 个自然日每天的备份清单：两库（`zjl_law`、`zjl_audit`）dump 文件非空、`gzip -t` 通过、SHA256 与远端 rclone 对象一致；③ 监控对单日备份缺失能发出告警 | `quality/reports/backup_7d_verify.json`（7 天逐日记录） | 1.5d（含 7 天窗口） | R1-07 |
| `[ ]` | D2-04 | **P0** | 从远端备份恢复演练与审计链验真 | D2-03 至少已产生远端备份（可在第 1 个备份后先演练，7 日连续性单独在 D2-03 追踪） | 在隔离演练环境拉取远端备份执行 `ops/backup/drill_restore.sh` 退出码 0；额外执行 `python` 调 `verify_chain(db)` 返回 `ok=True`、`broken=[]`；核对表数量与关键表行数与备份时点统计一致；演练完成后临时库全部清理 | `quality/reports/restore_drill_report.json` | 1.0d | R1-07 |
| `[ ]` | D2-05 | **P1** | staging 故障注入告警演练与首份复盘归档 | D2-01 | 在 staging 停掉 API 容器（或模拟高内存/队列积压），通知渠道收到告警的**首告延迟 ≤300s**；恢复容器后 5 分钟内收到恢复通知；按 `ops/postmortems/TEMPLATE.md` 填写一份真实演练复盘文档存入 `ops/postmortems/` | `quality/reports/staging_alert_drill.json`（T_fault/T_alert 时间戳与渠道回执）+ 复盘 md | 1.0d | R1-09 |
| `[ ]` | D2-06 | **P0** | staging 真实 LLM 与真实向量联通验收（含生产门禁回归） | D1-03、D2-01 | 在 staging 上跑 1 个 `level="internal"` 非涉密案件至 `lawyer_desk` 暂停：① `LlmUsageRecord` 该 case `mock=0` 占比 100%；② Worker 日志向量 Mock 回退次数 0；③ `LlmUsageRecord.agent_name` 非空占比 100%；④ 预算开关按 staging 设定生效 | `quality/reports/staging_real_pipeline_<date>.json` | 0.5d | R1-04 |

---

## Wave 3 —— 生产上线与核心安全/法律/合规验收（门禁 G3）

| 状态 | ID | 优先级 | 任务（SPEC 条款） | 内部 / 外部依赖 | 机器验收硬指标 | 证据归档与签字 | 估算 | V3.0 映射 |
|---|---|---|---|---|---|---|---|---|
| `[ ]` | D3-01 | **P0** | 生产发布冻结与签字变更单（§6 G3） | G0 全部 `[x]`、D1-01/02/03/04 全部 `[x]`、D2-02 通过 | 变更单写明：发布 commit SHA（CI 6/6 绿）、数据库当前版本与目标 `0012` head、备份文件路径、预计停机/影响窗口、回滚触发条件（如健康检查 5 分钟未恢复、核心冒烟失败）与回滚决策人 | 签字《生产变更审批单》归档 | 0.3d | R1-02、R4-01 |
| `[ ]` | D3-02 | **P0** | 生产发布与多租户 `0012` 迁移执行 + 双脚本验收 | D3-01 | ① 迁移前 `backup_prod.sh` 执行成功且远端已同步；② `python scripts/preflight_prod_upgrade.py` 退出码为 0（如有 WARN 须已在 D3-01 变更单中列明豁免）；③ 迁移后 `python scripts/verify_prod_r4.py` 退出码 0（29 表 `tenant_id NOT NULL`、默认租户存在、复合唯一约束、审计链完整、health 200）；④ 迁移前后核心业务表行数一致（增量除外）；⑤ 上线观察 1 小时无未恢复 P0 告警 | `quality/reports/prod_upgrade_preflight_<date>.json`、`prod_verify_r4_<date>.json` | 1.5d | R4-01 |
| `[ ]` | D3-03 | **P0** | 生产知识库种子导入与真实 `bge-m3` 向量重建（DS-02） | D1-02、D1-03、D3-02 | 在 `ENV=production`（严格禁止向量 mock）下执行种子（`commercial_as_draft=True`、`rebuild_embeddings=True`，建议批量预取加速并单独记录加速参数）；① `python -m backend.app.knowledge.verify_rollout --sample 20 --json` 退出码 0 且 `passed=true`；② 北大法宝 `draft` 条目数与预期一致且 `LawLibrary.search` 发布守卫违规数 0；③ `KbChunk` 向量维度 1024、无空向量；④ 生成报告含各状态计数与来源链接抽样 | `quality/reports/prod_kb_rollout_<date>.json` | 1.0d（含预取向量脚本化） | R1-03、R1-04 |
| `[ ]` | D3-04 | **P0** | 知识运营后台双人四眼实操 + 20 条引用律师人工复核签字（DS-02） | D3-03 | ① 两个独立角色账号（编辑员、复核员）在生产后台走完“新增/编辑 → 提交 `pending_review` → 驳回 → 再提交 → `published`（记录 `reviewed_by`）→ 版本回滚 → `deprecated`”，每步在 PG 审计表有对应记录；② 导出 20 条抽样（含法名、条号、生效日期、条文与官方 `source_url`），由执业律师逐条对照官方原文签署“一致”，**20/20 签字齐全** | 后台审计导出记录 + `quality/reports/prod_kb_20_citations_signed.pdf`（或扫描件路径登记） | 1.0d | R1-05、R1-06 |
| `[ ]` | D3-05 | **P0** | 生产 TOTP MFA 与 httpOnly Cookie/CSRF 验收（DS-04） | D1-07、D3-02 | ① SQL 核验生产管理员角色账号 `mfa_enabled=true` 比例 **100%**；② 真实 TOTP 登录集成测试：正确 6 位码登录 200、错误码登录失败并写 `LOGIN_MFA_FAILED` 审计、恢复码首次可用第二次拒绝；③ Playwright/HTTP 断言响应 Cookie 含 `HttpOnly` 与 `Secure`，JS `document.cookie` 与 `localStorage` 均读不到 access/refresh 令牌；④ Cookie 会话不带 `X-CSRF-Token` 发 POST 返回 400 且有 `CSRF_BLOCKED` 审计；若未实现“自动强制管理员开 MFA”拦截，报告如实注明现状 | `quality/reports/prod_auth_security_verify.json` | 0.5d | R2-04、R2-05 |
| `[ ]` | D3-06 | **P0** | 生产审计日根签名定时任务与无库离线验签（DS-04） | D1-04、D3-02 | ① cron/systemd timer 每日定时执行 `python -m backend.app.audit.anchor create`（或对应容器 exec 命令）已启用，锚定文件已同步至 `audit_anchor_remote_dir` 与异地 bucket；② 在无生产 DB 连接的环境取 3 份不同日期锚定文件运行 `python -m backend.app.audit.anchor verify <file>` 全部退出码 0；③ 篡改副本验签退出码非 0；④ `/audit/verify`（或脚本）返回链完整 | `quality/reports/prod_anchor_schedule_and_offline_verify.json` | 0.5d | R2-06 |
| `[ ]` | D3-07 | **P0** | PIPIA 法务签署与数据主体权利/销毁干跑演练（DS-04） | D1-07、D3-02 | ① 法务负责人签署 `docs/compliance/PIPIA.md` 评审页（签字版归档）；② 专用测试账号完成：`GET /privacy/export` 200 且包含本人数据导出、申请更正记录、密码校验 `POST /privacy/delete-request` 后账号个人标识匿名化且旧 access token 再请求返回 401；③ 数据销毁/保留策略干跑报告说明审计记录依法保留依据；演练仅作用于测试账号 | 法务签字文件归档路径 + `quality/reports/privacy_drill_report.json` | 1.0d | R2-07 |
| `[ ]` | D3-08 | **P0** | 涉密不出域门禁与跨租户隔离生产穿透测试（R-05、铁律⑥） | D3-02 | ① 在生产未部署私有模型（`LLM_PRIVATE_ENABLED=false`）时，向 `ModelRouter.complete` 以 `sensitivity=secret` 调用及触发涉密节点，断言 100% 抛 `SECRET_NO_PRIVATE_MODEL`，且出站代理/网关日志中公域 LLM 域名收到的涉密请求数为 **0**；② 自动化越权套件覆盖跨租户案件详情/列表、文书预览下载、客户信息、门户接口，全部返回 403 或 404，**200 数量 = 0** | `quality/reports/prod_tenant_and_secret_gate_test.json` | 0.5d | R4-01、SEC-05 |
| `[ ]` | D3-09 | **P0** | 100 条独立脱敏案例试点池 `pilot_v1` 建设与匿名化复核（DS-06） | D1-06 | ① 新建 `quality/eval_set/pilot_v1.jsonl` 与 `pilot_v1.meta.json`，共 **100 条独立案例场景**（覆盖 ≥6 案由分层，非 50 案例×6 任务拼凑），meta 含文件 SHA-256、授权来源说明与 caveat；② 程序正则扫描手机号/身份证/银行卡/邮箱/信用代码残留 **0**；③ 第二复核人逐条匿名化复核签字（记录姓名与日期）；④ 此时用 `--require-reviewed` 跑门禁验证**退出码必须 = 2**（负向阻断正确） | `quality/reports/pilot_v1_pii_and_negative_gate.json` + 匿名化复核记录 | 2.5d（含协调） | R2-01 |
| `[ ]` | D3-10 | **P0** | ≥30 条双标一致率达标与 `--require-reviewed` 正式门禁（DS-06） | D3-09 | ① ≥30 条双人独立标注完成，核心要素字段一致率 **≥90%**（或 κ≥0.85），分歧仲裁记录完整（仲裁人/理由/结论）；② 达标条目标记 `reviewed`/`agreed` 并由牵头律师签字确认更新 `meta.label_status`；③ 门禁命令 `python quality/run_eval_real.py --dataset pilot_v1 --outputs quality/reports/eval_pilot_prod --require-reviewed` 退出码 0；④ 使用 `--baseline` 做人工劣化注入测试，确认门禁退出非 0 阻断；⑤ 接入 staging/发布前门禁流程 | `quality/reports/eval_pilot_consistency.md`、`.json` + 仲裁与签字记录 | 2.0d 协调 + 1.0d 技术 | R2-02、R2-03 |
| `[ ]` | D3-11 | **P1** | 支付闭环沙箱验收或批准降级落地（DS-04） | D1-08、D3-02 | **二选一闭环**：A（权限已批）沙箱完成支付回调幂等（重复回调不重复入账）、退款、关单、每日对账任务无差异 + 构造差异触发告警；B（权限未批）系统界面/合同明示“退款需人工线下办理”，完成人工退款 + 工单登记 SOP 演练并附商务/财务签字 | `quality/reports/payment_acceptance_or_fallback.json` + 签字确认单 | 1.0d | R2-08 |
| `[ ]` | D3-12 | **P1** | SSH、密钥最小权限与轮换基线演练（DS-04） | D3-02 | ① 生产与 staging `sshd_config` `PasswordAuthentication no` 生效且密钥登录正常，运维 sudo 最小权限清单归档；② 执行 `SECRET_KEY` 轮换演练：旧 token 失效、新登录正常、全部后端实例同步一致；③ 对 `FIELD_ENC_KEY` 如实测试/核对代码是否支持双密钥过渡：若不支持无感轮换，演练报告写明停服窗口重加密步骤与已验证的回退备份；④ 依赖漏洞扫描复核报告无未处置 Critical/High | `quality/reports/host_key_hardening_drill.json` | 1.0d | R2-12 |
| `[ ]` | D3-13 | **P1** | 生产 OTel 全链路 trace 与按 `agent_name` 成本看板验收（DS-03、DS-05） | D3-02、D3-03 | ① `OTEL_ENABLED=true` 下跑 1 个 `internal` 非涉密案件到交付，在 trace 导出（OTLP collector 或 `OTEL_TRACE_FILE`）中按 `trace_id` 检索到 FastAPI 入口 + LangGraph 节点 + `llm.complete` span 关联链，且对应日志可按 `trace_id` 检索、敏感字段已脱敏；② 成本看板按 `agent_name` 展示各节点 token 消耗且本案非零；③ 预算上限测试能触发 `LLM_BUDGET_EXCEEDED`；④ 30 天线上漂移观测任务已排入运营日历（仅勾“监控已上线”，不提前宣称 30 天指标达标） | `quality/reports/prod_otel_and_cost_dashboard.json`（含 trace_id 与 span 截图） | 1.0d | R3-06、R3-07 |

---

## Wave 4 —— 容量、交付形态验收、试点推广与 Go/No-Go（门禁 G4）

| 状态 | ID | 优先级 | 任务（SPEC 条款） | 内部 / 外部依赖 | 机器验收硬指标 | 证据归档与签字 | 估算 | V3.0 映射 |
|---|---|---|---|---|---|---|---|---|
| `[ ]` | D4-01 | **P1** | Linux 4C8G 正式容量压测与扩容阈值定标（DS-07） | D1-01、D3-13（环境为 4C8G Linux 独立压测库） | 在独立压测库（禁止直接对客户生产数据压测）执行双层压测：① HTTP 轻接口 50 并发 P50/P95/P99 与 5xx 率；② 整案管道 worker concurrency 2/4/8 三档实测成功率（≥99% 档为安全档）、429 率（<1%）、每小时案件吞吐、单案排队+执行 P50/P95、平均输入/输出 token 与单案估算成本；③ 给出“100 案件/日”所需排班/队列时长结论与 8C16G 扩容触发阈值（CPU、队列积压、429 率），写入 `docs/ops/DELIVERY_SOP.md` | `quality/reports/capacity_4c8g_<date>.json` 与 `.md` | 2.0d | R4-03 |
| `[ ]` | D4-02 | **P0** | **形态 A（私有化交付包）**陌生 Linux 主机从零部署验收（DS-08） | D0-05、陌生 Linux 云主机 SSH（可由客户或测试账号提供） | 全新未缓存本项目镜像的 Linux 云主机上：`unzip` 起算 → `MANIFEST.sha256` 逐文件 100% 匹配且包内无真实 `.env` → `bash ops/deploy/init_prod_host.sh` 退出码 0 → 冒烟与 `ops/deploy/tenant_smoke.py` 全过；全程墙钟 **≤8 小时（≤1 人日红线，内控目标 ≤4 小时）**；交付管理员交接与备份/回滚脚本确认 | `quality/reports/private_bundle_cleanhost_timing.json`（精确到秒各阶段耗时）+ 客户/验收人签收记录 | 1.0d | R4-02 |
| `[ ]` | D4-03 | **P0** | **形态 B（SaaS 多租户）**新租户幂等开通与隔离验收（DS-08） | D3-02、D3-08 | 用 `python scripts/provision_tenant.py` 开通第 2、第 3 个真实/试点租户：① 重复执行幂等（不重复建角色/数据）；② 非超管携带其他租户 `X-Tenant-Id` 返回 403；③ 超管 impersonate 操作产生审计；④ `python ops/deploy/tenant_smoke.py` 对新租户全过；⑤ 记录单租户开通墙钟并写入 SOP | `quality/reports/saas_tenant_provision_acceptance.json` | 0.5d | R4-01、R4-02 |
| `[ ]` | D4-04 | **P1** | 运营/培训/合规三件套评审、实操考核与首期月报（DS-08） | D1-07、D3-07 | ① 法务对 `docs/compliance/` 下 PIPIA、隐私政策、服务协议、AI 内容标识、保留销毁 5 份文件全部签署评审意见；② 完成 ≥1 次面向真实律师/运营人员的培训：签到表齐全、考核成绩通过率 ≥80%（不合格补训记录）；③ 基于真实运行数据产出第 1 期运营月报（案件量、终审通过率、门禁拦截分布、单案 token 成本按节点拆分、告警事件与工单） | 培训签到/成绩单扫描件 + 法务评审签字版合规包 + `docs/ops/reports/monthly_01.md`（或交付档案路径） | 1.5d + 外部排期 | R4-04 |
| `[!]` | D4-05 | **P1** | 2–3 家种子律所试点开通与首案陪跑（30 天记录） | D4-02 或 D4-03（按客户形态）、EXT-09 | ① 每家签署试点/保密协议并开通独立空间；② 每家完成首案陪跑记录（入案→到律师终审耗时、交付文书哈希与律师审阅哈希一致证明、律师修改点记录）；③ 30 天运行汇总：试点 P0 问题 **100% 关闭**，P1 问题 100% 有 owner 与截止日；④ 外部律所未确认前保持 `[!]` | `quality/reports/pilot_30d_acceptance.md` + 试点负责人确认签字 | 外部 30 天窗口 + 内部 3d | R4-05 |
| `[ ]` | D4-06 | **P1** | 单案真实成本复盘与套餐报价定稿（DS-08） | D3-13、D4-05（如无试点则以 D3 期间真实账单复盘并注明样本口径） | 用 `scripts/unit_economics_r4.py` 与 `LlmUsageRecord`（区分 `model`、`tier`、`agent_name`、`fallback`）对账云知声/硅基流动**真实账单**，重点核对 `u2` 推理输出 token 占比与预估偏差；输出套餐报价表与毛利率测算（目标毛利率由商务/财务书面确认） | `quality/reports/unit_economics_review.md` + 商务/财务签字 | 1.0d | R4-06 |
| `[!]` | D4-07 | **P2** | K8s 测试集群验证与形态评审（条件项，非默认交付形态） | EXT K8s 测试集群（若公司无计划可不启用） | 二选一闭环：① 有测试集群：`python scripts/validate_k8s_manifests.py` 通过且测试集群 `kubectl apply` 成功、Pod 探针/PDB 生效、出具采用/不采用评审纪要；② 无集群或评审不采用：签署《维持 Docker Compose 交付形态决策书》后关闭本项，但证据中必须写明“未执行集群 apply”，严禁假标 apply 已测 | 集群验证报告或签字的形态决策纪要 | 0.5d 评审（或条件 2d） | R4-07 |
| `[ ]` | D4-08 | **P0** | V3.0 交付终审（Go/No-Go）与 16 项移交包签收（SPEC §7） | 合同适用范围内全部 P0 任务 `[x]`；质量轨道按合同口径完成或签边界声明 | ① SPEC §7 的 **16 项移交物逐项清点**齐全、可打开且路径登记完整；② 合同阻塞范围内未关闭 P0 问题数 = **0**；③ 遗留 P1/P2 事项全部有《风险接受与排期表》（owner + 截止日期 + 客户代表确认）；④ 客户/律所主任 + 商务负责人 + 法务 + 技术负责人签署《Go/No-Go 决策书》与《交付验收确认书》；⑤ 验收后更新 `TODO_V3.0.md` 里程碑勾选并归档 commit | 四方签字《交付验收确认书》与《Go/No-Go 决策书》原件归档 | 1.0d | V3.0 最终验收、M1–M4 |

---

## 门禁里程碑汇总（供自动化解析的勾选清单）

- [x] **G0 本机工程收口 Gate**：`D0-01`~`D0-08` 全部 `[x]`（尤其 `D0-01`/`D0-02` 终稿哈希一致与门户贯通测试通过，配置与回滚脚本加固完毕；各任务证据与 CI 6/6 绿绑定见上方验收记录）
- [ ] **G1 外部解锁 Gate**：当前计划投产路径所需的 `D1-01`~`D1-08` 中对应项全部 `[x]`（或按书面批准降级方案完成替代验收并记录）
- [ ] **G2 Staging 就绪 Gate**：`D2-01`~`D2-06` 全部 `[x]`（staging 四隔离、回滚 RTO ≤300s、7 日异地备份、恢复验链完整、5 分钟告警演练通过）
- [ ] **G3 生产上线与安全合规 Gate**：`D3-01`~`D3-08`、`D3-11`~`D3-13` 全部 `[x]`（生产发布迁移、知识库与 20 条人工复核、MFA/Cookie/审计锚定/PIPIA/涉密与租户隔离全过）
- [ ] **G4 质量与商业推广终验 Gate**：按客户合同勾选——① 若合同要求质量宣称，则 `D3-09`/`D3-10` 已 `[x]`；② 客户交付形态 `D4-02`（形态 A）或 `D4-03`（形态 B）已 `[x]`，`D4-01`/`D4-04`/`D4-06` 已 `[x]`，`D4-05`（试点）按合同周期完成，`D4-08` 四方签字移交完成

---

## 建议立即执行顺序（给下一位执行者/下个会话）

1. **先干本机 Wave 0（不需要等老板拍板）**：严格按 `D0-01` → `D0-02` 优先解决“双轨交付断点”，这是当前代码库最影响真实客户交付质量的 P0 缺口；随后并行/顺手完成 `D0-03`、`D0-04`、`D0-05`、`D0-06`、`D0-07`，最后做 `D0-08` 预校准压测。
2. **本机 Wave 0 完成后再向用户/管理层集中催办 EXT**：一次性把 EXT-01~05（服务器窗口、知识策略、模型额度、异地存储、分支保护）的签字/授权材料需求发给对应负责人，避免挤牙膏式反复索要权限。
3. **不要提前把本清单任何 `[ ]`/`[!]` 改成 `[x]`**：每改一项，必须先满足 SPEC §3.3 的 DoD-8 与本表“机器验收硬指标 + 证据归档”两列的全部条件。
