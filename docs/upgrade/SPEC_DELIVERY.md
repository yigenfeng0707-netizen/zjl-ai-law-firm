# 紫荆莲AI律所 · 生产交付收口规格书（SPEC Delivery）

- **版本**：Delivery-SPEC 1.0（交付收口专项）
- **基线 commit**：`8fc52c8`（CI 6/6 全绿；单元测试 285 passed、覆盖率 82%；本地真实 LLM + 硅基流动 `bge-m3` 全链路闭环证据见 `quality/reports/full_lifecycle_approval_real_llm_20261229.md`）
- **配套执行清单**：`docs/upgrade/TODO_DELIVERY.md`（唯一交付任务跟踪表）
- **与既有 V3.0 文档的关系**：`SPEC_V3.0.md` / `TODO_V3.0.md` 是 16 周功能演进路线与台账；本文件定义“把已有代码真正变成**客户可验收、生产可上线、出事可回滚、质量可证明、合规可签字**的交付物”的统一收口标准。V3.0 中已完成的功能代码不重复开发，但“代码完成 / 本机跑通”一律不等于“交付完成”。
- **效力优先级**：八条铁律（§3.1） > 本 SPEC 交付红线（§3.2） > 本 SPEC 条款 > V3.0 排期与人日估算。

---

## 1. 专家团会商纪要（真实分歧与裁决）

本次由六类专业角色并行审计代码与交付证据，全部结论均以仓库现有文件与实跑证据核对，不引用未核实的想象路径：

| 专家角色 | 审计职责 | 核心输入证据 |
|---|---|---|
| 法律业务与证据质量专家 | 法条引用、发布守卫、知识复核、真实案例评测集 | `backend/app/knowledge/rag.py`、`seed.py`、`verify_rollout.py`、`quality/run_eval_real.py`、`quality/eval_set/real_v1.meta.json` |
| 安全与数据合规专家 | 认证 MFA/Cookie、CSRF、涉密模型门禁、审计锚定、PIPIA、多租户隔离 | `backend/app/security/mfa_service.py`、`backend/app/api/v1/auth.py`、`frontend/src/api.ts`、`backend/app/middleware.py`、`backend/app/audit/anchor.py` |
| DevOps / SRE 专家 | 预检、发布、回滚、备份恢复、异地锚定、监控告警、主机/配置模板 | `scripts/preflight_prod_upgrade.py`、`scripts/verify_prod_r4.py`、`ops/deploy/*.sh`、`ops/backup/*.sh`、`.env.example` |
| 模型网关与成本专家 | 模型路由、并发限流、预算护栏、fallback 链、向量种子、节点成本归因 | `orchestrator/model_router.py`、`backend/app/observability/cost.py`、`quality/reports/llm_gateway_real_benchmark_20261229.md` |
| 测试与评测专家 | 单测/覆盖率/CI、E2E 覆盖矩阵、压测工具链、未复核数据门禁 | `tests/e2e/test_main_flows_e2e.py`、`tests/unit/test_eval_real.py`、`scripts/load_test_r4.py` |
| 商业化与客户交付专家 | 私有化交付包、多租户 SaaS、开通 SOP、培训考核合规包、报价与试点 | `scripts/build_delivery_bundle.py`、`ops/deploy/init_prod_host.sh`、`scripts/provision_tenant.py`、`scripts/unit_economics_r4.py` |

### 会商中的六项关键裁决（纠偏旧口径）

**裁决 D1（P0 头号缺口）：必须终结“双轨交付”，建立终稿哈希唯一真源。**
代码核验证实系统存在两条互不相通的交付路径：
- **A 轨（编排图自动管道）**：`POST /workbench/cases/{case_id}/approve`（`backend/app/api/v1/workbench.py:171`）恢复 LangGraph → `DeliveryAgent`（`backend/app/agents/delivery.py:33`）直接取图内存 `state["draft_result"]` 生成 `delivery_id` 并把案件置为 `delivered`；**不检查也不写入 `DocumentWorkspace`**。
- **B 轨（文书工作台 + 客户门户）**：`doc_workbench.py` 维护 `DocumentWorkspace`（`finalized` 状态与 `final_content_sha256`，见 `backend/app/models/__init__.py:901`）；客户门户（`backend/app/api/v1/portal.py:108`）**只展示 `status=="finalized"` 且 `final_content_sha256` 等于当前内容哈希的文书**。

直接后果：① A 轨 `/approve` 返回 `delivered=true`，客户门户却可能看不到任何终稿；② 律师在 B 轨改稿并终审（绑定哈希 H1）后，若 A 轨恢复交付的仍是 `draft_result`（哈希 H0），就发生“**批 A 交 B**”。此前 CI 的 E2E 6/6 覆盖 B 轨，真实管道测试覆盖 A 轨，两轨从未端到端串联验证，故双绿不能证明交付闭环。
**裁决**：律师批准交付时必须绑定明确的 `content_sha256`（版本哈希），服务端强制校验该哈希与当前待交付终稿一致；交付物落库后 `DocumentWorkspace` 必须进入有效 `finalized` 状态，客户门户可见内容哈希与律师审批哈希 100% 相等（规格 DS-01，任务 `D0-01`/`D0-02`）。

**裁决 D2：不重复建设已完成的 Cookie 鉴权，只验收生产联调。**
旧 TODO R2-05 仍按“前端 localStorage 改 httpOnly Cookie（3.0d）”估工。实测代码：后端 `auth.py:70-100` 已设 `httponly=True`（生产 `secure=True`），`middleware.py:141-149` 已对 Cookie 写请求强制 `X-CSRF-Token` 双提交校验；前端 `frontend/src/api.ts` 已不写入 `localStorage`（全文仅 1 处注释声明令牌不再写 localStorage）。**裁决**：R2-05 归为“验收联调项”（估工从 3d 降至 0.5d），重点查生产 HTTPS 下 `Secure` 属性、`document.cookie` 不可读、CSRF 拦截与跨子域 Cookie 域配置。

**裁决 D3：回滚禁止以 `0012` 数据库 downgrade 为常规手段。**
`ops/deploy/rollback_prod.sh` 明确只回应用镜像与代码、**不执行 schema downgrade**；而 `alembic/versions/0012_r4_multi_tenant.py` 的 `downgrade` 会删除 `tenant_id`、`tenants` 表并在非默认租户存在相同 `case_no` 时因恢复全局唯一约束失败。同时核验出 `rollback_prod.sh` 三处工程缺陷（本方案列入 `D0-06` 必改）：只重启 `api worker` 漏 `beat`、回滚末尾 `rm -rf "$SNAP"` 消耗唯一快照、默认参数硬编码生产主机且缺少环境显式确认保护。**裁决**：0012 升级后的回滚走“向后兼容 schema + 应用镜像回滚”；确有数据级灾难时才在维护窗口从已验证备份做 PITR/整库恢复，绝不在线盲跑 `alembic downgrade` 跨租户表结构。

**裁决 D4：评测门禁、审计验签命令一律按仓库真实入口写。**
- 评测门禁入口真实位置是 `quality/run_eval_real.py`（支持 `--dataset`、`--outputs`、`--require-reviewed`，退出码契约含未复核退出码 `2`），`scripts/run_eval_real.py` **不存在**。
- 审计锚定模块 `python -m backend.app.audit.anchor` 已具备 `create --out-dir ...`（链完整退出码 0，断链退出码 2）与 `verify <file> [--db-check]`（有效退出码 0，无效退出码 1；不加 `--db-check` 即离线验签），无需重复发明离线验签工具，交付缺口是**定时调度、外置同步与密钥/权限隔离**。
- `ops/postmortems/` 目录当前**不存在**，列入 `D0-07` 必建。

**裁决 D5：模型预算与兜底链不得“静默超支/静默打到失效端点”。**
- `model_router.py:267-277` 的日 token 预算护栏在 Redis 抛异常时 **fail-open 放行**（代码注释明确“不阻断业务”）。在未经授权预算失控风险下，交付级生产必须提供 `LLM_BUDGET_FAIL_CLOSED` 开关（新增项，`D0-04`）并默认开启；同时生产必须非零配置 `LLM_DAILY_TOKEN_BUDGET` 与 `LLM_DAILY_COST_BUDGET_CNY`。
- 实测已确认云知声官方直连的 6 款第三方模型 **403 欠费**、12 款长文抽取余额预扣不足 403，`minekuai` 中转 key **全 401**、原 antdigital 一级兜底 **402**。生产 `LLM_FALLBACK*` 只能填已通过真实 200 探测的端点（当前为云知声自研 `u2-flash`/`u2`），并在 SOP 写明 401/402/403 触发后**立即熔断剔除兜底槽位**（fallback 只认技术失败重试，禁止反复把故障请求打到欠费网关放大延迟）。

**裁决 D6：诚实对待真实评测集与压测口径。**
- `quality/eval_set/real_v1.meta.json` 明确记录：现有 `real_v1` 的 300 条是“50 个公开指导性案例 × 6 类评测任务”的机器预标候选（`label_status=pending_lawyer`），**不是 300 个独立案卷，未完成律师匿名化复核与双标**。因此 R2 交付验收必须新建 100 条独立脱敏授权案例池 `pilot_v1` 并做 ≥30 条双标，禁止拿合成/机器预标集宣称法律准确率达标。
- 云知声 `u2` 重推理模型安全并发 **≤4**（并发 8 出现 14/16 HTTP 429），`u2-flash` 并发 32 无 429。因此“50 并发 / 100 案件/日”压测必须区分 **HTTP 轻接口并发**与**受模型 RPM/并发约束的整案排队吞吐**，用队列削峰定容，禁止拍脑袋承诺“50 个 HIGH 推理并发 P95<10s”。

---

## 2. 交付目标与范围边界

### 2.1 交付完成（Production Delivery）的唯一判据
本项目的“交付”只有两种法定形态，签约时必须选定一种作为该客户合同主验收形态（另一形态可作为附加能力演示，不能混用验收记录）：
- **形态 A：律所私有化独立实例**——交付到客户指定（或客户专用的云主机）环境，使用 `scripts/build_delivery_bundle.py` 标准交付包 + `ops/deploy/init_prod_host.sh` 初始化，数据与模型密钥归客户/专属实例独立所有。
- **形态 B：SaaS 多租户托管服务**——生产 4C8G 主实例通过渐进多租户（`tenant_id` 强制过滤）为多家律所开通独立租户空间，使用 `scripts/provision_tenant.py` 幂等开通并做跨租户隔离验收。

无论形态 A 或 B，“交付完成”都必须同时满足以下五维闭环：
1. **功能真闭环**：从建案 → AI 辅助起草与检索 → 门禁校验 → 律师终审（绑定终稿哈希） → 交付落库 → 客户门户可见同一份文书，端到端可重复通过。
2. **环境真生产**：验收发生在目标生产（或形态 A 客户指定主机）环境，使用真实外部 LLM 与真实 Embedding，`LlmUsageRecord.mock=false`、无向量 Mock 回退。
3. **故障可回退**：发布前备份可恢复、上一版镜像可切换，实测 RTO ≤5 分钟；多租户迁移不在线做破坏性 schema 回退。
4. **安全与合规可签字**：MFA/Cookie/CSRF/租户隔离/涉密拒绝公域/审计链与离线锚定验签机器验证全过；PIPIA、知识复核、真实评测与合规文件有责任人签字（区分机器验收与人工签字）。
5. **运维可持续**：每日异地备份与校验、每日审计锚定外置同步、监控 5 分钟告警、事故复盘模板、操作/运维/培训手册齐备。

### 2.2 明确不做（Out of Scope / 保持铁律）
- 不做“AI 全自动无需律师签字出具生效法律文书”；不承诺案件胜诉率；AI 生成内容与免责标识始终随交付附带。
- 在私有模型未过商务/硬件门禁前，涉密（`secret`）LLM 任务一律拒绝公域调用（`SECRET_NO_PRIVATE_MODEL`），绝不通过把 `sensitivity` 改低或设 `mock=True` 绕过。
- CA 电子签章合同未到位前，只使用演示样章并强制 `legal_effect=false`，禁止任何“具备司法法律效力”文案。
- 不把 K8s 作为默认交付形态（仅在有测试集群时做条件验证，输出采用或不采用的书面决策）。

---

## 3. 不可突破红线与统一交付完成定义（DoD）

### 3.1 八条铁律（继承 V3.0 并落到机器断言）
| 编号 | 铁律 | 当前代码防线（已核验） | 交付必验断言 |
|---|---|---|---|
| 铁律① | AI 辅助与免责声明随交付 | `delivery.py` 注入显式/隐式 AI 标识与免责声明 | 交付文本/导出文件含免责声明与 AI 标识 |
| 铁律② | 失效法条零引用 | 检索发布守卫 `rag.py:175-209` + 引用核验 `verify_citation` | `verify_rollout` `failures=[]`；draft 条目检索返回 0 |
| 铁律③ | 无溯源不输出（引用须可溯） | `verify_rollout.py` 校验 `source_url`/`source` | 官方源引用 20/20 带国家法律法规数据库链接 |
| 铁律④ | 质量门禁未过不交付 | `graph.py:219-231` 仅 `gate.passed` 且律师 approved 进 `delivery` | `gate.passed=false` 时 `/approve` 拒绝或不产 `delivery_id` |
| 铁律⑤ | 律师终审 approved 才交付 | `graph.py` `lawyer_desk` `interrupt` + `workbench.py` `approve` | 未终审前无 `delivery_id`、`DeliveryAgent` 未运行 |
| 铁律⑥ | 涉密不出域 | `model_router.py:182-189` 抛 `SECRET_NO_PRIVATE_MODEL` | 公域 LLM 端点抓包/日志 0 条涉密请求 |
| 铁律⑦ | 全程可审计不可篡改 | `backend/app/audit/service.py` 哈希链 + `anchor.py` 根签名 | 篡改 1 条历史审计或锚定文件后验链/验签失败 |
| 铁律⑧ | 对外文案不夸大承诺 | 合规文案与 `legal_effect=false` 标记 | 全站文案与导出文书抽查无“保证胜诉/自动生效” |

### 3.2 本 SPEC 新增的 10 条交付红线（违反即验收一票否决）
1. **R-01 终稿哈希一致**：客户门户可见交付物 SHA-256 == 律师终审绑定的 `final_content_sha256`；不一致必须拒绝交付。
2. **R-02 生产零 Mock**：`ENV=production` 下 LLM 与向量任一发生 Mock 回退即为 P0 事故；验收期统计窗口内 `LlmUsageRecord` 新增行 `mock=true` 数必须为 0（显式离线测试除外，且不在生产库）。
3. **R-03 法宝草稿防泄漏**：未经知识复核流程转为 `published` 的北大法宝来源条目，在生产检索中返回条数必须为 0。
4. **R-04 密钥零入库/零明文外泄**：Git 跟踪文件、交付包、验收报告中不得出现真实 `sk-`/`pk-` 密钥；`.env` 永不进入 `git add`。
5. **R-05 租户零越权**：跨租户对案件、文书、客户、下载链接的访问自动化测试通过率 100%（预期全部 403/404），发现任一 200 即为阻断。
6. **R-06 不盲降多租户 schema**：`0012` 及以后多租户迁移的回滚不得未经预案审批执行破坏性 `alembic downgrade`。
7. **R-07 禁用失效兜底端点**：生产配置禁止出现已实测 401/402 的 `minekuai`、`antdigital` 端点；fallback 模型上线前必须实测 200。
8. **R-08 不拿机器预标冒充律师复核**：`label_status` 非 `reviewed`/`lawyer_reviewed`/`agreed` 的数据集严禁通过 `--require-reviewed` 门禁，且对外材料必须标注“合成/机器预标指标”。
9. **R-09 外部项不假完成**：依赖外部预算、硬件、律师工时、种子律所的任务，在外部证据（签字件/工单/真实运行记录）未归档前只能标 `[ ]` 或 `[!]`，严禁标 `[x]`。
10. **R-10 发布必绑可复现 SHA**：任何上线/试点发版必须对应 Git 已推送 commit，且该 SHA 的 CI 6 个 job（`lint`、`unit-test`、`security-scan`、`integration-test`、`build`、`e2e`）全部 `success`。

### 3.3 所有任务的通用交付定义（Definition of Done，简称 DoD-8）
`TODO_DELIVERY.md` 中任一任务要改为 `[x]`，必须同时满足：
1. 对应 SPEC 条款（`DS-01`~`DS-08`）的机器验收判据**全部通过**，且证据文件已存入 `quality/reports/`（报告内注明日期、commit SHA、环境标识，脱敏去密钥）。
2. 涉及代码改动的任务：`ruff check backend orchestrator worker`、`ruff format --check backend orchestrator worker` 通过，全量 `pytest tests/unit -m unit` 覆盖率 ≥70%，并推送 commit 后绑定精确 SHA 的 CI 6 job 全绿。
3. 涉及外部依赖的任务：外部解锁产物（合同/工单/余额截图去密钥/授权书）已归档或链接入证据文件。
4. 要求“人工签字”的任务：必须有签字人或复核人身份（执业证号/岗位角色）+ 签字时间 + 签字载体路径（扫描 PDF/电子签记录），代码里的自动注释不算签字。
5. 涉及数据库结构或数据批量变更：必须先跑 `ops/backup/backup_prod.sh` 生成备份并通过 gzip 与 SHA256 校验，且回滚步骤经桌面推演或沙箱演练。
6. 报告与文档同步：若任务改变了配置、命令或状态，需同步更新 `DELIVERY_SOP.md` / `TODO_V3.0.md` 对应映射说明（保持不重复造口径）。
7. 安全复核：新增端点有权限依赖与审计事件；新增敏感数据字段有加密或最小化理由；测试失败不得以 `|| true`、`-k` 跳过或删断言蒙混通过。
8. 测试与临时产物清理：临时 Docker 容器/卷/进程与临时脚本已清理，不触碰无关业务容器与数据卷，`git status` 无不明未跟踪残留。

---

## 4. 目标交付环境拓扑与隔离矩阵

### 4.1 逻辑拓扑
```text
客户/律师浏览器 ──HTTPS──> Nginx (web, TLS1.2+, 静态前端+反代)
                               │
                        FastAPI (api) ── Celery Broker (Redis) ── Worker / Beat
                               │                                   │
                 PostgreSQL(pgvector) <──── 所有持久化/Checkpoint ───┘
                               │            └─ 业务表 + LlmUsageRecord + AuditLog + Checkpointer
                        MinIO (S3, 加密/按租户前缀)   Audit Anchor ──同步──> 异地对象存储(rclone)
                               │
                 外部/私有模型网关（仅非涉密公域）      涉密模型网关（私有实例，未部署前强制拒绝）
                 ├─ 云知声官方 MaaS（u2-flash/u2-med/u2）
                 └─ 硅基流动（BAAI/bge-m3, 1024维向量）
```

### 4.2 环境隔离矩阵（staging 与生产“四隔离 + 预算隔离”）
| 维度 | 本机开发/隔离验证 | staging（旧 2C2G 或同构测试机） | 生产（4C8G 主实例） |
|---|---|---|---|
| `ENV` | `development` / `test` | 生产同构配置但显式隔离资源 | `production`（严格模式） |
| 数据库 | 独立临时 PG（用完销毁） | **独立 PG 实例或独立库名**，绝不指向生产库 | 生产 PG（升级前全量备份） |
| 对象存储 | 临时 MinIO bucket（用完销毁） | **独立 MinIO/bucket**，前缀独立 | 生产 bucket |
| 支付 | mock / 沙箱 | **仅沙箱或 mock**，禁连生产商户号与回调地址 | 真实商户号（审核通过后）或人工降级方案 |
| LLM / Embedding | 真实 key 仅用于验证脚本 | 独立配额/小预算 `LLM_DAILY_TOKEN_BUDGET`（如 ≤200 万） | 正式额度 + `LLM_BUDGET_FAIL_CLOSED=true` + 日/月成本预算 |
| 数据内容 | 合成数据或脱敏数据 | **只用合成/授权脱敏数据**，禁直接复制未脱敏生产卷 | 客户授权真实业务数据 |
| 发布脚本安全 | 不执行远程部署脚本 | 显式 `CONFIRM_TARGET_ENV=staging` 与环境变量白名单 | 显式 `CONFIRM_TARGET_ENV=prod` + 签字变更单号 |

---

## 5. 专项技术规格（条款化 `DS-01` ~ `DS-08`）

### DS-01 交付一致性：终稿哈希唯一真源（映射任务 D0-01、D0-02）
**状态模型**：`Case` 与 `DocumentWorkspace` 必须在交付点收敛——
- 律师在工作台查看的“待审草稿”必须物化为 `DocumentWorkspace` 的一个确定版本行（`version` + `content_sha256`），并与 LangGraph state 中用于终审的草稿建立映射（若 `draft_result.content` 尚未同步进工作台，在交付物生成前以其生成/同步首个基线版本，或由 `doc_workbench` 终审与编排 resume 共用同一终稿记录）。
- **接口契约（`POST /workbench/cases/{case_id}/approve`）**：
  - `ApproveRequest` 增加字段 `expected_content_sha256: str = Field("", description="律师审阅的终稿SHA-256，approved时强烈建议/生产必传")`；为防旧前端未传参造成“闭眼批准”，**生产（`is_production`）下 `action=="approved"` 时 `expected_content_sha256` 必填**（非生产兼容留空则取服务端当前锁定版本，并在响应 `warnings` 中提示）。
  - 服务端在 `db.commit()` 记录 `LAWYER_APPROVED` 审计前，先在同事务/同一行锁内校验：目标终稿 `ws.status=="finalized"` 且 `ws.content_sha256 == ws.final_content_sha256`（或由本次审批原子地锁定 `final_content_sha256 = 当前内容SHA256` 并生成 `final_version`）；若传了 `expected_content_sha256` 且与之不等，抛 `DomainError(code="FINAL_HASH_MISMATCH")`（HTTP 映射 **409**，主异常处理器需补充该码到 409 分支）并写 `LAWYER_APPROVE_REJECTED_HASH_MISMATCH` 审计，**绝不调用 `compiled.invoke` resume**。
- **编排与 `DeliveryAgent` 契约**：
  - resume 时把审批锁定的 `final_content_sha256` 与 `final_version_id` 注入 state；`DeliveryAgent.run` 交付的内容必须取自该锁定终稿（哈希不一致直接抛错，不得静默交付 `draft_result` 旧内容）。
  - `delivery_result` 增加 `content_sha256` 与 `doc_version_id` 字段；交付记录持久化（含 `delivery_id`）的内容与哈希同步到客户门户可见查询路径（门户 `portal.py` 查询的终稿与 `delivery_id` 关联）。
  - 交付完成后：`Case.status="delivered"`，`DocumentWorkspace.status="finalized"`，`DocumentWorkspace.final_content_sha256 == Delivery.content_sha256`。

**DS-01 机器验收断言（8 条全过才算交付，单测 + 真实图测试 + E2E 三层覆盖）**：
1. 编排跑到 `lawyer_desk` interrupt 时：`delivery_id` 不存在、`DeliveryAgent` 不在 `AgentRun` 成功行中、`case.status != delivered`。
2. 律师 `approved` 且哈希匹配：`/approve` 返回 200，`delivered=true`，`delivery_id` 非空，`case_status` 最终为 `delivered`，`agents_done` 覆盖 16 节点。
3. 交付后客户账号调用客户门户文书接口：返回 200，响应正文的 SHA-256 == `DocumentWorkspace.final_content_sha256` == `delivery_result.content_sha256`。
4. **防“批 A 交 B”**：律师审阅后若他人在工作台修改正文（使 `content_sha256 != final_content_sha256` 或 `version` 递增），携带旧 `expected_content_sha256` 调 `/approve` 返回 409 `FINAL_HASH_MISMATCH`，无 `delivery_id` 生成，无 resume 发生。
5. **审批后篡改门户不可见**：交付完成后直接篡改工作稿正文哈希不一致时，门户按 `portal.py` 既有守卫不再返回该文书。
6. 门禁未过（`gate_result.passed=false`）或 `lawyer.action=rejected`：即使调用 approve 也不产 `delivery_id`（驳回进入 `human_degrade` 分支，按现有图逻辑断言）。
7. 驳回分支：`action="rejected"` 且 `comments` 非空时成功 resume 到人工降级/整改路径；`comments` 为空返回 400 `COMMENTS_REQUIRED`。
8. 每次通过/驳回/哈希冲突均产生对应 `AuditLog`，执行 `verify_chain` 返回 `ok=True` 且 `broken=[]`。

### DS-02 知识库上线与引用溯源（映射 D1-02、D1-03、D3-03、D3-04）
- **发布基线**：`official`（国家法律法规数据库等官方源）状态 `published`；`北大法宝`/`pkulaw.com` 商业源初始一律 `draft`（`seed.py:607-616`），只有经知识后台 `kb_admin.py` 复核状态机 `draft -> pending_review -> published`（`approve` 写 `reviewed_by/reviewed_at` 并同步 `kb_chunks`）才能被检索返回。
- **检索守卫**：`rag.py:175-209` 对 `law`/`precedent`/`risk_rule` 强制 `status='published'` 且现行有效；`verify_rollout` 的发布守卫抽样违规数必须为 0。
- **向量严格模式**：`ENV=production` 时 `rag.embed` 失败直接抛 `DomainError(EMBED_UNAVAILABLE)`，禁止回退 1024 维 `mock_embed`；种子重建开启严格环境变量。
- **性能基线（已实测可复现）**：使用 OpenAI 兼容 `/embeddings` 数组批量预取（每批 32 条，解析 `data` 时**按 `index` 排序对齐文本**），1,119 条法条向量预取实测 **13.7–18.5s**，1,234 块全量真实 `bge-m3` 种子落库总耗时 **47.8–71.7s**（对比逐条串行 297.2s 提速约 4–6 倍），向量维度必须全部为 **1024** 以匹配 `pgvector vector(1024)`。
- **人工 20 条签字**：机器 `verify_rollout` 通过后，另导出 20 条抽样（含法律名称、条号、生效日期、当前内容哈希、官方 `source_url`）交执业律师对照国家法律法规数据库网页逐条勾选签字；只有“机器退出码 0 + 20 份人工签字齐”才允许把 R1-06 标完成。

### DS-03 模型网关、并发与成本治理（映射 D0-03、D0-04、D1-03、D2-06）
- **生产推荐已验证参数组合**（非密钥参数，供 `.env.example` 与 SOP 引用）：
  | 用途 | 建议配置 | 已实测约束 |
  |---|---|---|
  | `LLM_EMBED_BASE` / `LLM_EMBED_MODEL` | `https://api.siliconflow.cn/v1` / `BAAI/bge-m3` | 1024 维；单次 ~90ms，支持数组批量 |
  | `LLM_FALLBACK_BASE` / `LLM_FALLBACK_MODEL` | `https://maas-api.unisound.com/v1` / `u2-flash` | 并发 ≤32 零 429；复杂任务含少量 reasoning tokens |
  | `LLM_FALLBACK2_BASE` / `LLM_FALLBACK2_MODEL` | `https://maas-api.unisound.com/v1` / `u2` | 安全并发 **≤4**；重推理输出 token 多（单次数千至上万），耗时长 |
  | 主档 LOW / MID / HIGH | 优先使用经小额真实抽取测试通过的模型（当前自研基线 `u2-flash`/`u2-med`/`u2`；若客户购买第三方模型包，须先验证长文抽取无 403 余额拦截） | 主档与两级兜底不得全部指向同一高并发瓶颈推理模型 |

- **新增预算开关**：`Settings` 新增 `llm_budget_fail_closed: bool = False`（env `LLM_BUDGET_FAIL_CLOSED`）。逻辑：预算读取 Redis 异常时，若 `llm_budget_fail_closed=True` 抛 `DomainError(code="LLM_BUDGET_UNAVAILABLE")`（拒绝调用），为 False 时记录 warning 并放行（保持现状默认，不破坏老单测）。生产 SOP 要求显式设 `true`。
- **fallback 与预算关系**：主模型 HTTP 429/5xx 触发 fallback 时，fallback 客户端同样受全局超时与敏感级约束；SOP 要求运维每日检查 `LlmUsageRecord.fallback` 比例，**fallback 率连续 1 小时 >5% 触发告警**（说明主档在欠费/限流）。
- **节点成本归因**：`LlmUsageRecord.agent_name` 已通过 `current_agent_name` ContextVar 自动填充（`D` 前序提交已落地并实跑 `missing_agent_name_count=0`）；成本看板按 `agent_name` 聚合报表为必验项，成本金额展示注明“项目内置单价估算，非官方账单”。

### DS-04 安全与合规交付（映射 D0-07、D1-07、D3-05~07、D3-08、D3-11、D3-12）
- **Cookie/CSRF 生产验收**：确认生产响应头 `Set-Cookie` 对 `zjl_access_token`、`zjl_refresh_token` 含 `HttpOnly; Secure; SameSite=...`；`document.cookie` 无令牌；`localStorage.getItem` 无任何令牌键；跨站或缺失 `X-CSRF-Token` 的 Cookie 会话 POST 返回 400（审计 `CSRF_BLOCKED`）；反向代理/Nginx 必须把 HTTPS 协议头（`X-Forwarded-Proto`）正确传给 uvicorn（否则 FastAPI 无法正确判断 `is_production` 下的 Secure Cookie 与重定向）。
- **TOTP MFA 验收**：代码基于 `backend/app/security/mfa_service.py`（6 位 TOTP，±1 时间窗，HMAC 摘要恢复码一次性核销）。交付要求：生产管理员角色 `mfa_enabled=true` 比例 **100%**（用 SQL 审计而非口头确认）；如系统暂无“强制未开 MFA 管理员不得进后台”的策略开关，则通过“上线前由运维逐人核对开启 + 超管后台巡检 SQL”验收，并在报告中如实注明“非自动强制锁死（可选后续加固项）”，禁止把未实现的自动拦截写成已有能力。
- **审计锚定与外置同步**：
  - 每日通过 systemd timer / cron 调用 `python -m backend.app.audit.anchor create`（或容器内 `docker compose ... exec -T api python -m backend.app.audit.anchor create`）。
  - 因 `anchor.py` 采用 **HMAC 对称签名**，离线验签所需密钥与生产 `.env` 隔离保管（仅交安全负责人/内审人员保管，不放在外置共享目录）；外置锚定文件同步到 `audit_anchor_remote_dir`（对应外部独立挂载或对象存储同步目录）。
  - 离线验证流程：取外置锚定 JSON 副本到**无生产数据库连接**的机器执行 `python -m backend.app.audit.anchor verify <file>`（不带 `--db-check`），确认退出码 `0` 且 JSON `valid=true`；篡改任意字符退出码 `1`。
- **PIPIA 与销毁**：`docs/compliance/PIPIA.md` 需法务签字；`/privacy/export` 与 `/privacy/delete-request` 演练需记录“导出内容完整性、删除后匿名化字段样例、令牌吊销（旧 token 调接口 401）、审计记录保留原因（法定举证义务而非违规保留个人身份）”；销毁干跑只操作专用测试数据，禁止对真实客户数据干跑。
- **支付闭环**：仅在支付宝商户审核与退款接口权限通过后验收沙箱自动退款/关单/对账；未通过前以书面《支付能力边界确认单》确认降级为人工线下退款 + 系统工单登记，且在 R2 里程碑里作为“已批准降级”关闭，不虚构自动退款已上线。

### DS-05 发布、回滚、备份与监控（映射 D0-06、D0-07、D2-01~05、D3-01、D3-02）
- **预检与后验命令**：
  - 升级前：`python scripts/preflight_prod_upgrade.py`（退出码 `0` 全 PASS；`2` 为 BLOCK；`1` 为 `--strict-warn` 下 WARN 超阈；生产仅允许经变更单明确豁免的非阻断 WARN）。
  - 升级后：`python scripts/verify_prod_r4.py`（全部 PASS 退出码 0，任一 FAIL 退出码 2）。
- **`deploy_prod.sh` 与 `rollback_prod.sh` 加固验收**（在 mock SSH 沙箱与 staging 双层测试）：
  - 发布/回滚脚本必须要求显式环境确认变量（如 `CONFIRM_TARGET_ENV=prod` 才允许操作默认生产 host `47.98.35.86`），未设置直接 `exit 1`，杜绝本机误执行默认参数打到生产。
  - `rollback_prod.sh` 必须：`api worker beat` 三个服务一起恢复并等待 healthy；默认**保留** `releases/<ts>` 快照目录（供二次回滚与事后审计，只有显式传 `--prune-snapshot` 才清理）；回滚后输出当前 git SHA（来自 `previous_sha` 或快照元数据）并做 `releases/.current_sha` 对齐；数据库 schema 保持当前版本。
  - `deploy_prod.sh` 默认禁止 `SKIP_TESTS=1` 和 `SKIP_BACKUP=1`，除非显式二次确认紧急变更单号并在发布日志醒目标红。
- **备份与恢复**：`ops/backup/backup_prod.sh` 同时覆盖 `zjl_law` 与 `zjl_audit` 两库、本地保留 7 天、`ZJL_BACKUP_REMOTE` 经 rclone 异地复制；连续 7 日校验包含：文件非 0 字节、`gzip -t` 通过、SHA256 清单存在且与远端对象一致。恢复演练在隔离库执行 `ops/backup/drill_restore.sh`，并额外执行 Python 审计链 `verify_chain` 返回 `intact=true`（`drill_restore.sh` 本身目前只核对表数量/行数与 audit_logs 条数，因此把 `verify_chain` 补进演练验收步骤清单）。
- **监控告警 5 分钟红线**：staging 故障注入（如 `docker stop zjl-api`）后，从故障发生时间戳到通知渠道（邮件/webhook/值班群）收到第一条告警的时间差 `T_alert - T_fault ≤ 300s`；恢复后收到恢复通知；事故复盘按 `ops/postmortems/TEMPLATE.md` 记录影响面、根因、时间线、改进项与负责人。

### DS-06 真实法律质量评测门禁（映射 D1-06、D3-09、D3-10）
- **独立数据池**：新建 `quality/eval_set/pilot_v1.jsonl` 与 `pilot_v1.meta.json`，100 条为**独立案例场景**（非同一案例拆 6 问凑数），覆盖劳动、合同、公司、侵权、婚姻家事、建工/知产等高频案由，标注案由、难度、地域与审级标签；meta 文件记录每文件 SHA-256、来源授权说明、caveat。
- **PII 双检**：程序自动正则扫描（手机号、身份证、银行卡、邮箱、统一社会信用代码）残留数必须为 0；第二人人工逐条核对当事人真实姓名、住址细节匿名化，签署《匿名化复核记录》。
- **双标阈值**：随机抽取 ≥30 条由两名执业律师独立标注、互不可见，计算字段一致率与 Cohen's κ；裁决口径沿用 V3.0 SPEC LAW-02：**字段一致率 ≥90%（核心要素字段）或 κ≥0.85 方可判定一致性达标**，未达标批次进行分歧仲裁（写仲裁人、理由、最终标签），仲裁后仍有 >10% 无法达成一致的字段类别必须列入系统能力边界说明。
- **门禁接入**：使用真实存在的命令：
  `python quality/run_eval_real.py --dataset <数据集名> --outputs <报告目录> --require-reviewed [--baseline <基线报告.json>]`。
  三项必过：① 未复核 `pending_lawyer` 数据集运行时退出码恒为 `2`；② 复核达标后退出码 `0` 并输出分层报告；③ 人为篡改输出构造指标劣化时用 `--baseline` 门禁能阻断退出非 0。CI/staging 门禁**只有 D3-10 完成后才开启强制阻断**（防止现在开启把日常 CI 卡死在缺标注数据上）。

### DS-07 容量与性能压测定标（映射 D0-08、D4-01）
- **双层压测口径**：
  1. **接入与读接口层**：用 `scripts/load_test_r4.py`（HTTP 层）测 `/api/v1/health`、登录后列表查询、案件详情等，给出 50 并发下的 P50/P95/P99、HTTP 5xx 率、PG 连接池使用率。
  2. **整案编排吞吐层**：批量经 `POST /workbench/cases/start` 投递非涉密 `level="internal"` 脱敏案件（若 `LLM_PRIVATE_ENABLED=false`，避免用 `secret` 案件把管道打到预期拒绝的私模门禁），统计：单位小时完成至 `lawyer_desk` 的案件数、每案 P50/P95 耗时（从入队到 interrupt）、429 错误率、Redis 队列积压长度随时间曲线、单案平均输入/输出 token（含 reasoning token）与估算成本。
- **模型并发约束红线**：推理重模型 `u2` 并发调用 >4 会大面积触发 HTTP 429，因此 Celery 全局 worker 并发数与 `ModelRouter` 高推理请求必须错开：压测报告必须实测 **2、4、8** 三档 worker concurrency，找出满足“HTTP 429 率 <1%、成功率 ≥99%”的最大安全整案并发，并据此反推“100 案件/日”需要的最小开通时长（例如单案平均 ~120s、安全整案并发 2–4，则日处理 100 案需连续运行数小时而非瞬时并发完成），如实写入 SOP。
- **正式验收环境**：正式报告必须在 Linux 4C8G（或客户同规格云主机）独立测试库完成；本机 Docker `--cpus=4 --memory=8g` 结果只能作预校准参考并明确标注。

### DS-08 交付包、开通、培训与 Go/No-Go（映射 D4-02~06、D4-08）
- **形态 A（私有化交付包）验收**：在**从未构建过本项目镜像的陌生 Linux 云主机**执行：`unzip` 交付包 → 逐文件核对 `MANIFEST.sha256`（`BUNDLE_INFO.json` 版本与 commit 一致）→ 确认包内**不含 `.env`**（只允许 `.env.example`/env 模板）→ 填实例配置 → `bash ops/deploy/init_prod_host.sh` → 自动冒烟 + `ops/deploy/tenant_smoke.py` 全过。墙钟从 `unzip` 完成起算至冒烟通过，要求 **≤1 人日（硬上限 8 工时，内控目标 ≤4 小时）**。
- **形态 B（SaaS 多租户开通）验收**：`python scripts/provision_tenant.py` 幂等开通新租户（重复执行返回 `created=false`/幂等且不产生重复角色或脏数据）→ 跨租户 403/404 → 非超管 `X-Tenant-Id` 越权 403 → 超管 impersonate 有审计 → `ops/deploy/tenant_smoke.py` 全过。
- **三件套与报价**：
  - 培训：基于 `docs/ops/OPERATIONS_TRAINING_KIT.md` 落地真实培训，留签到表、成绩表（≥80% 通过率，不合格者补训复考）、培训现场照片或线上会议记录。
  - 合规包：`docs/compliance/` 下 `PIPIA.md`、`隐私政策.md`、`服务协议.md`、`AI_CONTENT_LABELING.md`、`DATA_PROCESSING_RETENTION.md` 共 5 份文件须经法务逐份评审签字（现行版本保留未签草稿状态，签字版另存归档目录）。
  - 报价：用 `scripts/unit_economics_r4.py` 与真实账单/用量回填 `u2` 推理 token 高占比成本，给出套餐报价与毛利率底线（禁止按估算单价掩盖真实推理输出 token 消耗）。

---

## 6. 分波次门禁与关键路径（Gate G0 → G4）

```text
G0 本机工程收口（零外部依赖：D0 组任务，尤其 DS-01 终稿哈希绑定）
      │  ← 必须与外部审批并行推进，不等外部资源才写代码
      ▼
G1 外部解锁 Gate（EXT-01~07 中当前阶段必需项拍板，未解锁项显式标 [!]）
      │
      ▼
G2 Staging 就绪 Gate（隔离四要素 + 发布/回滚 RTO≤5min + 异地备份连续7日 + 恢复与告警演练通过）
      │
      ▼
G3 生产上线与合规 Gate（0012 迁移与知识库上线、双人后台验收、MFA/Cookie/审计锚定/PIPIA/涉密与租户隔离全过）
      │
      ├─（质量对外宣称附加门）真实双标 100 试点集门禁通过 → 才允许对外宣称“经真实案例验证”
      ▼
G4 试点与商业 Go/No-Go Gate（4C8G 压测定标 + 交付形态 A 或 B 验收 + 培训/合规签字 + 试点复盘 + 四方签字）
```

**关键路径（Critical Path）**：
`DS-01 代码收口（D0-01）` → `外部服务器/预算/知识策略拍板（EXT-01/02/03）` → `staging 与回滚备份演练（G2）` → `生产发布与 0012 迁移（D3-02）` → `知识库导入与引用人工复核（D3-03/04）` → `合规安全穿透（D3-05~08）` → `客户选定形态验收（D4-02 或 D4-03）` → `Go/No-Go 移交（D4-08）`。
**并行轨道**（不阻塞常规生产上线，但独立阻塞对外质量宣称）：真实数据授权（EXT-06）→ 100 条脱敏复核（D3-09）→ 双标一致率与门禁（D3-10）。
在 G3 完成而质量轨道（D3-10）尚未完成时，系统可在“AI 辅助起草 + 强制律师终审”的**受控试用（Trial）口径**上线，所有界面/报告继续明示真实评测集建设中；若客户合同将“真实评测指标达标”列为合同验收前置条款，则 D3-10 升格为合同阻断项，必须在合同中写明。

---

## 7. 最终交付移交包清单（Handover Package，16 项）

`D4-08` 验收时，`deliverables/`（或合同指定交付目录，不入 Git 的敏感项单独加密介质交付）须包含以下 16 项，逐项核对 SHA-256 清单与签收人：

1. 《交付验收确认书》（含形态 A/B、版本 commit SHA、镜像 digest、部署拓扑、合同验收条款勾选）。
2. 《Go/No-Go 决策书》（老板/业务负责人、律所主任、法务、技术负责人四方签字）。
3. 生产/实例资产清单（服务器实例 ID 与规格、IP/域名与证书到期日、数据库与 Redis/MinIO 实例清单，不含密码）。
4. 账号与密钥交接单（超管账号已改初始密码证明、管理员 MFA 100% 开启核验截图/查询结果、外部模型与 Embedding 账号归属说明、密钥保管责任人）。
5. 最终版本发布记录（commit SHA、GitHub Actions run URL/ID 6 job 全绿证明、`alembic current` 版本、构建产物 `MANIFEST.sha256`）。
6. 升级预检与升级后验收输出（`preflight_prod_upgrade.py` 与 `verify_prod_r4.py` 完整 JSON/文本日志，退出码 0）。
7. 知识库上线报告（`verify_rollout` 20/20 机器 JSON、法条发布态统计、法宝 draft 守卫 0 违规证明、Embedding 非 Mock 证明）。
8. 20 条引用律师人工复核签字原件（PDF/扫描件）。
9. 端到端交付一致性验收报告（DS-01 8 条断言、客户门户可见同哈希文书截图/JSON、完整 trace 链路）。
10. 安全与租户隔离验收报告（Cookie/CSRF/TOTP、SECRET 公域零外呼证明、跨租户越权 0 通过、SSH/密钥基线检查表）。
11. 审计链与离线锚定验签包（全链 `verify_chain` intact、近 7 日锚定文件副本、无 DB 离线验签通过日志与密钥保管说明）。
12. 备份与恢复演练包（连续 7 日备份校验记录、恢复演练日志、`drill_restore` 结果与审计链恢复后验链完整证明、RTO 实测）。
13. 发布与回滚演练包（至少 staging 1 次发布+1 次回滚完整计时日志，RTO ≤300s，含 `beat` 健康验证）。
14. 合规签字包（法务签署的 PIPIA、隐私政策、服务协议、AI 内容标识规范、数据保留销毁制度、PII 匿名化复核与数据主体权利演练报告）。
15. 质量评测包（若 G3 前完成质量轨道：100 条脱敏池 meta 与 SHA-256、≥30 条双标一致率与仲裁报告、`--require-reviewed` 门禁报告；若未完成：附《质量验证状态与宣传边界声明》）。
16. 运维与培训运营包（《DELIVERY_SOP.md》、`ops/SOP.md`、`docs/ops/OPERATIONS_TRAINING_KIT.md`、培训签到与考核记录、监控告警联系人表与通知渠道测试回执、事故复盘模板位置、压测定标报告与扩容阈值、商业报价与单位经济确认单或试点陪跑计划）。

---

## 附：本方案状态约定与诚实声明
- 本 SPEC 撰写时已核对仓库真实文件，不存在把“规划中脚本”写成“现成脚本”的情况；明确标注为新建的文件（如 `ops/postmortems/TEMPLATE.md`、`quality/eval_set/pilot_v1.jsonl`）均已在 `TODO_DELIVERY.md` 指定唯一创建任务。
- 本次专家团会商与文档编写本身**不代表**任何生产上线、律师复核或试点验收已经完成；对应任务初始状态一律如实标 `[ ]` 或 `[!]`。
