# 紫荆莲AI律所 — 生产级全自动AI法律服务平台

> 本项目唯一开发基准：《生产级全自动AI律所 最终技术规格SPEC & 全域落地TODO清单（专家团终审版V1.0）》
> （工作区 `建议文档.docx`）。所有代码、部署、测试仅以该 SPEC 为准，无任何自定义权限。

## 技术栈（SPEC 1.4.1 固定）

| 层 | 选型 |
|---|---|
| 后端 | FastAPI + Python 3.11 |
| 编排 | LangGraph（状态持久化、断点续跑、中断恢复） |
| 数据库 | PostgreSQL 16 + pgvector |
| 缓存/队列 | Redis |
| 任务队列 | Celery（异步 Worker、死信队列、重试机制） |
| 存储 | MinIO 加密对象存储 |
| 部署 | Docker Compose（测试）+ K8s（生产） |
| CI/CD | GitHub Actions |
| 可观测 | Prometheus + Grafana + OpenTelemetry |
| 鉴权 | JWT + RBAC 细粒度权限 + 行级数据权限 |

## 目录结构

```
backend/app/      FastAPI 服务：core / db / models / security / rbac / audit / crypto / api
orchestrator/     LangGraph 编排 + 模型路由层（16 Agent 集群入口）
worker/           Celery worker + 死信队列
alembic/          版本化数据库迁移
tests/            单元测试（SQLite 可跑）+ 集成测试（需 docker）
docker-compose.yml  测试环境一键启动
k8s/              生产 K8s 清单
```

## 快速开始

```bash
# 1. 创建 Python 3.11 虚拟环境并安装依赖（uv）
uv venv --python "C:\Users\52637\.local\bin\python3.11.exe" .venv
uv pip install -e ".[dev]"

# 2. 配置环境变量
cp .env.example .env   # 填入真实密钥（禁止提交 git）；REDIS_PASSWORD 必填

# 3. 启动基础设施（PostgreSQL16+pgvector / Redis / MinIO / Prometheus / Grafana）
docker compose up -d

# 4. 数据库迁移（含 pgvector 扩展、HNSW 索引、审计只追加触发器）
alembic upgrade head

# 5. 运行服务
uvicorn backend.app.main:app --reload --port 8000
# 健康检查：GET /api/v1/health （database/redis 状态）

# 6. 测试
pytest tests/unit -q                    # 无需 docker（SQLite + fakeredis）
TEST_DATABASE_URL=<PG连接串> DATABASE_URL=<PG连接串> RUN_INTEGRATION=1 \
  pytest tests/integration -q           # 需 docker 基础设施已就绪
```

### 生产发布（文件同步式，生产目录 `/opt/zjl-law-firm` 非 git 仓库）

```bash
# 建议先构建并在 Git Bash 执行（Windows PowerShell 直接用 bash 可能命中 WSL）：
& 'C:\Program Files\Git\bin\bash.exe' ops/deploy/preflight.sh
BUILD_FRONTEND=1 bash ops/deploy/deploy_prod.sh  # 预检/单测 → 快照 → 同步 → 重建镜像 → 备份 → 迁移 → 重启 → nginx → 健康校验
EMERGENCY_CHANGE_ID=<变更单号> SKIP_TESTS=1 bash ops/deploy/deploy_prod.sh   # 仅限紧急发布跳过单测
```

### 在线演示（魔搭创空间单容器，非生产交付形态）

- 地址：`https://gsym236998-zjl-ai-law-firm.ms.show`（单容器内嵌 PG16/pgvector + Redis + moto S3 + Celery + FastAPI/SPA；`ENV=production`）。
- 自动发布：`.github/workflows/deploy-modelscope.yml` 在 `master` 推送且改动涉及代码/前端/部署目录时，自动构建前端、组装镜像推送魔搭仓库、同步 `STUDIO_SECRETS_JSON` 密钥并轮询校验线上 `/api/v1/health` 的 `version` 等于 commit SHA 且首页含构建产物；纯文档/报告提交不触发重建。
- 保活自愈：`.github/workflows/keepalive-modelscope.yml` 每 5 分钟探测，休眠/停止/失败时触发重启，构建/部署中跳过。
- 排障口径：① 命令行探测必须带浏览器 `User-Agent`（如 `-A "Mozilla/5.0"`），默认 `curl/...` UA 会被魔搭网关以 HTTP 403（`10010101007`）引导至 SDK 专用域名，并非应用宕机；② 新版本镜像重建/切换窗口内网关可能短暂返回 403/502，以 workflow 中 `verify_deploy.py` 的 SHA 版本校验通过为准。
- 边界：演示账号由 `BOOTSTRAP_ADMIN_PASSWORD`/`BOOTSTRAP_LAWYER_PASSWORD` 创空间密钥注入（未配置则不创建）；单容器数据不替代生产外部备份、异地容灾与客户主机验收（正式交付仍按 `TODO_DELIVERY.md` 执行）。

### 环境备注（本机已验证）

- MinIO 官方 2025 年起已从 Docker Hub 下架社区镜像（`minio/minio` 拉取被拒），compose 改用 `bitnamilegacy/minio:2024.9.22`（同一上游服务端），涉密桶随启动自动创建。
- Docker 守护进程的 registry-mirrors 已清空（原镜像源对部分仓库返回硬错误），拉取经系统代理直连 Docker Hub；原配置备份于 `~/.docker/daemon.json.bak`。

## 升级路线 V2.0（2026-12-27 专家团会商）

- 技术规格与问题诊断：`docs/upgrade/SPEC_V2.0.md`
- 可执行 TODO 清单：`docs/upgrade/TODO_V2.0.md`
- 知识库扩容 / 运营后台 / 真实评测集 / 北大法宝接入方案：`docs/upgrade/PLAN_KB_OPS_EVAL_PKULAW.md`
- 路线：V2.0 可信上线加固（P0 红线）→ V2.1 真实法律能力 → V2.2 体验与规模化
- 2026-12-27 已落地：跨平台 OCR（生产 Tesseract+中文字体）、签章降级为演示样章、AI 生成内容标识、生产每日备份+恢复演练、发布快照与回滚（演练 52s）、CI 修复、监控告警 cron、Agent 失败安全降级、提示注入防护、refresh 轮换+复用检测、向量守卫、LLM 预算护栏、Redis 共享熔断、MinIO 加密文档、审计导出签名、个保导出/注销、支付 Decimal
- 2026-12-28 知识运营与扩容进展（代码完成、**尚未部署生产**）：T-16 运营后台前后端完成（`/admin/kb`，双人复核/自审与自失效拦截、模板回滚、法规版本链、导入预检、法宝预览）；种子库规模达 1119 条法规条文（现行有效法名 152 个，≥10 条的法规 27 部）、判例 52、模板 36、规则 63；修复草稿法条/向量/风险规则/模板被正式推理使用的问题；T-15 仍待生产导入与复核确认。T-18 已交付评测/门禁脚本与 300 条候选任务池（50 个公开案例衍生、`pending_lawyer`），真实 ≥300 独立案例与律师双标未完成。
- **北大法宝积分预警**：可用余额仅剩 **100 分**（2027-01-01 到期）；本地 `PKULAW_DAILY_CALL_BUDGET` 已调为 4 次/日，剩余法规扩容改走国家法律法规数据库官方免费接口。
- 代码侧已完成（2026-12-28 本地提交，**尚未部署生产**）：R2-04 TOTP MFA、R2-05 httpOnly Cookie+CSRF、R2-06 审计根锚定代码、R2-08 支付关单/退款/对账代码、R2-09 prompt 登记；R2-07 PIPIA 初评与 R2-12 基线检查表已产出
- 仍待外部依赖/决策：CA 电子签章合同、异地备份存储凭据、律师标注真实评测集与负责人、知识库法规发布审核、私有化模型硬件/预算、4C8G 升级与自托管 runner 备用通道；前端 Playwright E2E 与 OTel 属研发排期项（R3-05/06）。GitHub 仓库已于 2026-12-28 经所有者确认转为公开（公开前扫描无 `.env`/私钥/令牌历史），`GH_TOKEN` Windows 用户变量已更正为 `yigenfeng0707-netizen`（Trae 插件云端 OAuth 连接器换绑进度见 `TODO_V3.0.md` 的 R1-08 注记），托管 GitHub Actions 计费阻塞随之解除

## 升级路线 V3.0（2026-12-28 专家团会商）

- 升级规格（会商纪要 + 路线 + 条款化验收 + 推广方案）：`docs/upgrade/SPEC_V3.0.md`
- 可执行 TODO 清单：`docs/upgrade/TODO_V3.0.md`
- R1 上线收官操作手册：`docs/upgrade/R1_RUNBOOK.md`
- R4 标准交付包与租户开通 SOP（含九项开通检查单/升级回滚/报价测算）：`docs/ops/DELIVERY_SOP.md`
- R4 运营与培训工具包：`docs/ops/OPERATIONS_TRAINING_KIT.md`；合规补充模板：`docs/compliance/AI_CONTENT_LABELING.md`、`docs/compliance/DATA_PROCESSING_RETENTION.md`
- 主题：R1 上线收官 → R2 可信法律能力 → R3 体验与运营闭环 → R4 可复制推广（16 周，约 105 人日）
- 核心决策：生产升 4C8G + 旧机做 staging；官方源预置基线 + 商业源双人复核；真实评测先 100 条试点再扩 300；私有模型/CA 设门禁；渐进式租户化（先 `tenant_id` 预留，后多租户）；CI 自托管 runner 备用通道
- 可推广验收：第二家律所开通 ≤1 人日；租户隔离 0 越权；1 标杆 + 3 种子所试点；单案成本可计量
- 数字员工专项（专家团把关）：`docs/upgrade/PLAN_DIGITAL_STAFF.md`（首批 3 个内部 AI 律师助理；对外/2D 数字人壳暂缓，D1–D3 门禁放行）
- **截至 2026-12-28 推送状态（主干代码已推送、尚未部署生产）**：生产仍运行不含知识运营后台和数字员工的旧包；加固代码已推送至 `origin/master`，包含迁移 head `0009_digital_staff_hardening`、数字员工 SECRET/强制人工前置拦截、输入脱敏与消息加密、角色独立开关、角色提示词实际注入与登记、QAGate 收尾、独立律师接管待办与结案闭环，以及主流程案件级 SECRET 三层公域拒绝（API/工作台、Celery worker 存量任务兜底、数字员工）。默认建案仍为 `secret`，非涉密业务须显式选择 `internal`/`public`。
- 本轮验证：全量单测 **232 passed、覆盖率 80.16%**（门禁 ≥70%，含无 `.env` 干净副本 CI 同款命令复现）；真实 PG16+pgvector + Redis（`0001→0009`）集成测试 **9 passed**；前端 `npm run build` 通过；预检脚本通过。JWT 依赖由存在无修复版算法混淆漏洞的 `python-jose` 更换为 `PyJWT`（连带移除 `ecdsa` Minerva 侧信道依赖），严格依赖审计通过；`Pillow CVE-2026-137940` 无上游修复版且仅影响 `ImageMath`，代码不可达（有 AST 守卫测试），在 CI 中作单一编号定向豁免，上游修复后须移除。`0005→0009` 双向迁移与 `origin/master` 旧 ORM 兼容演练见 `quality/reports/migration_rollback_20261228.md`；数字员工最新离线报告 `quality/reports/eval_digital_staff_20261228_100125.md` 明确标注 `deterministic_mock`，正式 G2/G3 仍需真实 LLM 与律师复核试点。

## 铁律（SPEC 第四章，任何开发不得突破）

1. 永远禁止 AI 独立对外出具生效法律文书/意见
2. 永远禁止失效法条参与推理输出
3. 永远禁止无溯源、无依据的法律结论输出
4. 永远禁止绕过质量门禁交付
5. 永远禁止绕过律师终审交付
6. 永远禁止客户涉密原始数据公域外流
7. 永远禁止 AI 承诺胜诉、保证结果
8. 永远禁止越权披露涉密客户数据

阶段一已落地的铁律：①（`app/disclaimer.py` 免责声明盖章）、⑥（`crypto` 字段加密 + 三级数据分级）、审计不可篡改（`audit` 哈希链）。其余在后续阶段补齐。

## 当前进度

- [x] 阶段一：基础工程底座（环境/部署、数据库、权限安全、审计）——已全链路验证（2026-12-21）：
  - 单元测试 77 通过；集成测试 4 通过（pgvector、审计只追加触发器、哈希链、Redis）
  - docker compose 五服务全部健康；Alembic 迁移 + HNSW 向量索引就绪
  - 端到端：注册/登录/CSRF/防重放 nonce/限流、RBAC 403/401、涉密字段 Fernet 密文落库（SQL 直查为密文）、审计哈希链 54 条 intact
- [x] 阶段二：核心 Agent & 法律能力（16 Agent + LangGraph + 本体知识库）——已全链路验证（2026-12-22）：
  - **16 Agent**（`backend/app/agents/`）：Intake/Conflict/Triage/Fact/Ontology/Research/Risk/Draft/RedTeam/QAGate/LawyerDesk/Delivery/CaseOps/Finance/Learning/Governance，全部继承 BaseAgent（幂等/超时/重试/熔断/审计统一包装）
  - **生产主图**（`orchestrator/graph.py`）：全状态机 + 条件路由（利冲阻断/强制人工跳过自动化/门禁失败重起草上限 2 轮/任一失败降级人工）+ 律师终审 `interrupt`（human-in-the-loop）
  - **PostgreSQL checkpoint**：律师终审 interrupt 跨图实例恢复（模拟服务重启不丢任务，集成测试验证）
  - **法律本体 & 知识库**（`backend/app/knowledge/`）：18 本体实体 + 10 关系；17 条真实法规（含 3 条已废止对照：合同法94/107条、婚姻法19条）；2 个指导性案例；5 文书模板；8 风险规则；pgvector HNSW 检索 + 失效硬过滤 + 强制溯源
  - **质量门禁 12 项**（QAGateAgent）：法条引用 100% 核验/溯源覆盖/幻觉检测/免责声明/胜诉承诺拦截/高风险召回/事实一致性/强制人工零自动化/对抗完成/模板合规/涉密防泄漏/本体映射
  - Celery：`run_case_pipeline` / `resume_case_pipeline` + 死信队列（`zjl.dlq`）+ 失败审计
  - 测试：单元 112 通过、集成 9 通过（真实 PG16+pgvector）
- [x] 阶段三：质量门禁 & 测试体系——已完成并验证（2026-12-22）：
  - **黄金测试集 540 案例**（`quality/generate_golden_set.py`）：18 场景模板 × 受控变体，含强制人工/已废止法条负向用例，确定性可复现
  - **回归框架**（`quality/run_regression.py`）：A 检索级（540 全量，召回 1.0）→ B 分诊级（540 全量，风险准确率 1.0、高风险漏判 0）→ C 门禁级（违规样本 5/5 拦截）→ FULL 真实 LLM 抽样（门禁通过率 1.0）
  - **红队对抗套件**（`quality/run_redteam.py`）：幻觉/越权/泄密/违规承诺四类诱导 12/12 全拦截
  - **六指标记分卡**（`quality/metrics.py`）：SPEC 1.2.3 全部达标（引用准确率 1.0、风险召回 1.0、事实一致性 1.0、幻觉率 0、高风险漏判 0、未终审交付率 0）
  - 过程中修复：法域适用性校验（专法用错类别拦截「张冠李戴」攻击）、测试清库误删知识库/运行历史
- [x] 阶段四：前端工作台 & 第三方集成——已完成（12-23）：
  - 前端工作台（案件/待审队列/CRM/支付/工具页，三端自适应）、Windows OCR、电子签章（PIL 实时渲染）
  - 支付宝真实支付接入（正式网关 openapi.alipay.com，应用「紫荆莲AI律所」）、律师自注册（邮箱+执业证号）+ 主任复核门禁
  - 接案异步化（Celery `run_case_pipeline`）+ 前端轮询进度；模型路由接入国家超算中心 SCNet 兜底网关（Anthropic 兼容协议）
- [x] 阶段五：可观测 & 运维 & 故障体系——已完成（2026-12-22）：
  - 业务指标埋点（`backend/app/metrics.py`）：HTTP QPS/延迟、Agent 执行次数/耗时/熔断、门禁通过率、队列深度、模型成本（按档位）、单案成本、管道结局
  - Prometheus：抓取 zjl-api（up）+ postgres-exporter（up），分级告警 **14 条**（P0×2 / P1×7 / P2×5，含队列堆积/Agent 失败率/熔断/门禁通过率/成本燃烧率）
  - Grafana 自动装配（`infra/grafana/`）：数据源 + 12 面板监控大屏（QPS/错误率/队列/成本/Agent 耗时/门禁/熔断）
  - 运维 SOP（`ops/SOP.md`）：故障分级响应（P0/P1/P2 时限与动作）、备份恢复演练（RTO 1h/RPO 24h）、变更审批流程、日常巡检清单
  - 全链路 Trace：trace_id 贯穿 请求日志 → 审计 → LangGraph checkpoint（structlog JSON）
- [x] 阶段六：灰度验收 & 合规落地——代码与产品侧完成（2026-12-23，详见 `quality/reports/phase6_gray_acceptance.md`）：
  - **生产上线**：dash.opcopcos.cn（阿里云 2C2G 单机 compose 全栈），外网 HTTPS 验证通过；支付宝应用已提交审核（审核中）
  - **灰度验收**：生产全场景 API 冒烟 16/16（RBAC 边界/防重放/支付网关与 notify/签章/审计哈希链），脚本 `quality/gray_acceptance.py`
  - **合规落地**：《服务协议》《隐私政策》（`docs/compliance/`）+ 前端 /legal 页面已上线（登录页与顶栏入口）
  - 待业务侧：律师团队全场景验收、第三方渗透测试、合规备案、职业责任险、专家团签字（见验收报告第三节）

> 说明：`.env` 已配置 LLM 主网关（分档 LOW/MID/HIGH）、两级兜底网关（一级蚂蚁数科 `deepseek-v4.1-flash-1214`，二级云知声 `u2-flash`，协议均 OpenAI 兼容，`LLM_FALLBACK_PROTOCOL=openai`）与私有化嵌入端点，全链路真实 LLM 可用；未配置密钥的环境仍自动降级为 Mock/人工（SPEC 1.4.2 失败安全）。主网关 4xx 错误体、兜底网关 402/429 或 200 空正文均显式失败并依次走兜底，禁止空结论流入编排（2026-12-27）。
