# 标准交付包与多租户开通 SOP（V3.0 R4-02 / SPEC SCALE-01、SCALE-02）

- 文档版本：v1.0（2026-12-28 编制，随代码仓库版本化）
- 适用版本：V3.0 R4 及以上（含 Alembic `0012_r4_multi_tenant` 多租户迁移）
- 目标指标：新所/新租户干净环境从零部署并跑通冒烟 **≤1 人日**（自动化脚本目标 <30 分钟，不含人工商务/CA/支付配置确认）；代码回滚 **≤5 分钟**
- 铁律声明：本系统为“AI 辅助 + 执业律师终审”，签章当前为演示样章（`legal_effect=false`），不承诺胜诉。

---

## 1. 交付包组成与完整性校验

仓库根目录执行打包器生成标准交付 zip（自动排除 `.env`、密钥与缓存目录）：

```bash
python scripts/build_delivery_bundle.py
# 产物：quality/releases/zjl-delivery-<时间戳>.zip（含 MANIFEST.sha256 与 BUNDLE_INFO.json）
```

交付包内容（对应 SPEC §7.2）：

| 子包 | 载体 | 说明 |
|---|---|---|
| 部署包 | `docker-compose.prod.yml` + `ops/deploy/docker-compose.tenant.yml` + `infra/docker/Dockerfile.api` | 多实例隔离 compose、API/Worker/Beat/Nginx 镜像与容器编排 |
| 脚本包 | `ops/deploy/init_prod_host.sh`、`ops/deploy/tenant_smoke.py`、`scripts/provision_tenant.py`、`ops/backup/backup_prod.sh` | 主机从零初始化、租户级冒烟、一键开通租户、数据库备份 |
| 配置包 | `ops/deploy/env.tenant.example` + `/api/v1/tenants` 接口配置覆盖 | 容器网络环境变量模板；租户级品牌/签章/知识模块/模型端点/支付开关/角色中文名覆盖 |
| 升级回滚包 | `alembic/versions/*` + `ops/deploy/rollback_prod.sh` + 本文档 §6 | 数据库迁移与代码回滚分离规程 |
| 合规与验收包 | `docs/compliance/*` + 本文档 §5 九项检查单 + `docs/ops/OPERATIONS_TRAINING_KIT.md` | 服务协议/隐私政策/PIPIA/AI 标识说明/留存说明；首案陪跑与月度运营模板 |

目标机解压后先校验清单（防止传输损坏或篡改）：

```bash
sha256sum -c MANIFEST.sha256   # Linux 宿主机
```

## 2. 环境基线与配置清单

- 硬件基线：4C8G 推荐（最小 2C2G 低并发体验档）；Linux x86_64；Docker 24+ 与 Compose v2；磁盘 ≥40GB SSD；开放 80/443（或自定义 `WEB_PORT`/`API_PORT`）与出站 HTTPS（模型网关、OCR、支付回调）。
- 网络说明：容器内应用通过 Docker 内网连接 `postgres:5432`、`redis:6379`、`minio:9000`。`Settings.database_url` 由 `POSTGRES_USER/PASSWORD/HOST/PORT/DB` 自动拼接（无需单独配置 `DATABASE_URL`）。
- 受限网络镜像源：当 Docker Hub `registry-1.docker.io` 不可达时，通过 `PYTHON_BASE_IMAGE` / `NGINX_IMAGE` 指定可用镜像代理（默认值分别为官方 `python:3.11-slim` 与 `nginx:alpine`）：

```bash
export PYTHON_BASE_IMAGE=docker.m.daocloud.io/library/python:3.11-slim
export NGINX_IMAGE=docker.m.daocloud.io/library/nginx:alpine
```

关键 `.env` 字段清单（完整模板见 `ops/deploy/env.tenant.example`，由 `init_prod_host.sh` 自动生成强随机密钥）：

| 分组 | 必填/关键变量 | 要求与默认值 |
|---|---|---|
| 安全密钥 | `SECRET_KEY`、`FIELD_ENC_KEY` | 生产强校验：`SECRET_KEY` ≥32 随机字符；`FIELD_ENC_KEY` 为合法 Fernet 密钥（生成后固定，变更会导致历史密文字段不可解） |
| 数据库 | `POSTGRES_PASSWORD` | 强随机密码（禁用 `change-me-strong-password`），生成后不可随意轮换 |
| Redis | `REDIS_PASSWORD` | 必填强密码（compose `--requirepass` 挂载） |
| MinIO | `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | 强随机对象存储凭据；桶名 `MINIO_BUCKET_SECURE=zjl-secure`；对象按 `tenants/{tenant_id}/...` 前缀隔离 |
| 模型网关 | `LLM_API_BASE`/`LLM_API_KEY`（及低/中/高/兜底分档键） | 留空时模型路由走 Mock；生产必须配置真实网关并实测 `/api/v1/health` |
| 向量模型 | `LLM_EMBED_BASE` / `LLM_EMBED_KEY` / `LLM_EMBED_MODEL` | 生产**禁止静默回退 Mock 向量**（SPEC KB-03）：一旦配置端点调用失败将报 `EMBED_UNAVAILABLE`。切换模型后必须 `python -m backend.app.knowledge.seed --rebuild-embeddings` 重建向量空间 |
| 签章默认 | `SEAL_ORG_NAME` / `SEAL_NO` | 租户未覆盖时的默认所名与备案编号；可通过租户后台逐租户覆盖 |
| 支付 | `ALIPAY_APP_ID` / `ALIPAY_APP_PRIVATE_KEY` / `ALIPAY_PUBLIC_KEY` | 未配置自动为 Mock 支付模式；正式开通须填商户真实密钥并配置公网 `PUBLIC_BASE_URL` 回调 |
| 限流/成本 | `RATE_LIMIT_PER_MINUTE`（默认 120/用户/分钟）、`LLM_DAILY_COST_BUDGET_CNY`（200） | 防重放窗口 `REPLAY_WINDOW_SECONDS=300`；成本超预算自动阻断并告警 |

## 3. 干净环境从零部署

### 3.1 一键脚本（推荐）

在目标 Linux 主机解压交付 zip 并 `cd` 到解压目录后执行：

```bash
chmod +x ops/deploy/init_prod_host.sh
# 交互安全推荐：密码不传则由脚本生成强随机值并仅在终端打印一次
ADMIN_USERNAME=platform_admin \
TENANT_NAME="XX律师事务所" \
bash ops/deploy/init_prod_host.sh
```

脚本幂等执行顺序（已存在 `.env` 与账号不覆盖、不重置密码）。所有 `up -d` 显式带 `--pull "${PULL_POLICY:-missing}"`：本地已有镜像直接使用（避免 Compose v5 默认策略在离线/受限网络强制访问 Docker Hub），本地缺失的镜像自动拉取一次：

1. 检查 Docker / Compose v2；无 `.env` 时从 `env.tenant.example` 派生强随机密钥生成 `chmod 600 .env`。
2. `frontend/dist` 不存在时执行 `npm ci && npm run build`（`SKIP_FRONTEND_BUILD=1` 或打包器已含 dist 时跳过）。
3. `docker compose -f docker-compose.prod.yml -f ops/deploy/docker-compose.tenant.yml up -d postgres redis minio` 并等待健康。
4. 构建 `zjl-api:latest`（若预置镜像可用 `PREBUILT_IMAGE=zjl-api:tag` 直接打标，免构建）。
5. 执行 `alembic upgrade head` → 初始化 RBAC（9 角色）、默认租户 `default`、初始 `super_admin` 账号。
6. 灌入法律知识底座种子（`python -m backend.app.knowledge.seed`；`SKIP_KB_SEED=1` 可跳过；配置真实 Embedding 后加 `--rebuild-embeddings` 重建）。
7. 启动 `api / worker / beat / web`，等待健康检查通过后运行 `ops/deploy/tenant_smoke.py`（健康→登录→租户上下文→审计哈希链校验→建测试客户与案件→二次审计链校验）。

常用可选参数：
- `ZJL_INSTANCE=firm2`：修改容器名前缀（配合 `API_PORT`/`WEB_PORT`/`COMPOSE_PROJECT_NAME` 可在同一主机并存多套实例）。
- `SKIP_KB_SEED=1` / `SKIP_FRONTEND_BUILD=1`：跳过对应耗时步骤。

### 3.2 手动等价步骤（排障用）

```bash
docker compose -f docker-compose.prod.yml -f ops/deploy/docker-compose.tenant.yml up -d postgres redis minio
docker compose -f docker-compose.prod.yml -f ops/deploy/docker-compose.tenant.yml run --rm -T -e PYTHONPATH=/app api python -m alembic upgrade head
docker compose -f docker-compose.prod.yml -f ops/deploy/docker-compose.tenant.yml run --rm -T -e PYTHONPATH=/app api python -m backend.app.knowledge.seed
docker compose -f docker-compose.prod.yml -f ops/deploy/docker-compose.tenant.yml up -d api worker beat web
curl -fsS http://127.0.0.1:8799/api/v1/health
```

## 4. 第二家律所 / 新租户开通 SOP

多租户架构下，“第二家律所”优先在同一平台以**独立租户（tenant_id）**开通（数据行级隔离 + MinIO 前缀隔离 + 独立配额与品牌配置）；若客户要求物理独立实例，则另起 `ZJL_INSTANCE` 并在 `default` 租户开通。

### 4.1 一键开通（REST API 幂等）

```bash
# 准备租户配置覆盖文件 firm2_config.json（可选）：
# {"brand_name":"XX律所","seal_org_name":"XX律师事务所","seal_no":"真实备案号",
#  "knowledge_modules":{"rag":true},"model_overrides":{"llm_low_model":"u2-flash"}}

python scripts/provision_tenant.py \
  --base-url http://127.0.0.1:8799 \
  --username "$PLATFORM_ADMIN" --password "$PLATFORM_ADMIN_PWD" \
  --tenant-id firm_hz_01 --name "杭州XX律师事务所" \
  --admin-username firm_hz01_admin --admin-password "$FIRM_ADMIN_PWD" \
  --admin-email admin@firmhz01.example.cn \
  --max-cases 500 --max-users 30 \
  --config-file firm2_config.json \
  --out onboarding_firm_hz_01_receipt.json
```

幂等语义：租户已存在（`GET /tenants/{tenant_id}` 返回 200）时仅按需同步名称、配额与配置覆盖，返回 `created: false`，不重复创建管理员、不重置密码。配置覆盖非法（含 `api_key` 等密钥字段）返回 400 `INVALID_TENANT_CONFIG`。

### 4.2 开通后人工确认（30 分钟内完成）
1. 将初始管理员账号安全交付客户负责人，首次登录强制绑定 MFA；密码通过独立安全通道传输。
2. 核验 `GET /api/v1/tenants/current` 的 `effective_config`（品牌、签章所名/备案号、模型端点、知识模块）无误。
3. 通知平台超管需要跨租户运维时可用请求头 `X-Tenant-Id: <tenant_id>` 临时切换（响应头同步回显 `X-Tenant-Id`）；普通租户用户携带该头会返回 403 `TENANT_FORBIDDEN`。
4. 停用客户租户：`PATCH /api/v1/tenants/{tenant_id} {"status":"suspended"}` 立即生效（既有 JWT 与登录一并拒绝，恢复 `active` 即恢复）。

## 5. 开通检查单（九项强制门禁）

> 全部九项通过并签字后，方可交付客户正式使用。证据截图/JSON 归档至项目交付档案。

| # | 检查项 | 核验方法 | 通过标准 | 结果(□通过) |
|---|---|---|---|---|
| 1 | 权限 | 超管、本租户 admin、普通 lawyer 三种角色分别登录调 `GET /tenants`、`GET /cases/{他租户案件ID}`、`X-Tenant-Id` 切换；MFA 设置页检查 | 非超管读租户列表 403；跨租户访问 403/404；普通用户 `X-Tenant-Id` 切换 403；管理员/律师已绑定 MFA | □ |
| 2 | 加密 | `.env` 权限 `ls -l`；抽查 DB `users.real_name_encrypted`、`clients.name_encrypted`；MinIO 下载原文比对 | `.env` 权限 `600`；`FIELD_ENC_KEY` 显式固定且非空；DB 字段为密文；下载文件与原件一致 | □ |
| 3 | 审计 | 超管调 `GET /api/v1/audit/verify`；跨租户执行操作后复查 | `intact=true`（全局哈希链连续，`tenant_id` 仅作归属列）；PG `audit_logs`/`client_timeline` UPDATE 被触发器拒绝 | □ |
| 4 | 备份 | 执行 `bash ops/backup/backup_prod.sh`；检查 `backups/` 产物与 sha256 清单 | 备份非空、gzip 校验通过、sha256 文件生成；cron 每日 02:00 已配置；异地 `ZJL_BACKUP_REMOTE` 按合同约定配置 | □ |
| 5 | 告警 | 配置 `ALERT_WEBHOOK_URL` 后触发一次测试告警（或核对 `alerts.log`/成本预算超限日志） | Webhook 可达或 `alerts.log` 正常落盘；审计链断链/预算超限/成本超阈值告警可触发 | □ |
| 6 | 支付 | 创建小额支付订单（正式环境配商户密钥，验收环境沙箱/mock 明确标注） | 非 Mock 模式下支付宝返回真实下单参数/二维码；回调验签路径可达；mock 模式界面明示不产生真实扣款 | □ |
| 7 | OCR | 上传含中文文字的图片或扫描 PDF 作为证据并触发 OCR（`/api/v1/evidence` 流水线） | 中文 OCR 正常返回非空文本（镜像内 `tesseract-ocr-chi-sim` 已安装）；低置信度标记合理；失败可重试 | □ |
| 8 | 向量 | 配置真实 `LLM_EMBED_*` 后执行 `python -m backend.app.knowledge.seed --rebuild-embeddings`；检索已知法条 | 向量检索命中真实法条且返回溯源（法名+条号）；生产未依赖 Mock 向量（未配置 `LLM_EMBED_*` 时显式声明为演示向量模式） | □ |
| 9 | 门禁 | 提交涉密案件（`level=secret`）验证模型路由与引用；跑 `ops/deploy/tenant_smoke.py` | 涉密案件强制私有化模型或阻断公域外发（铁律⑥）；证据引用门禁/人工终审门禁生效；冒烟脚本退出码 0 | □ |

## 6. 升级与回滚说明

### 6.1 标准升级流程
1. **升级前检查与备份**：确认磁盘空间 ≥10GB；执行 `bash ops/backup/backup_prod.sh` 并验证备份文件 sha256；记录当前镜像 digest（`docker inspect zjl-api --format '{{.Image}}'`）或 git tag 作为回滚锚点。
2. **运行升级前只读预检脚本（R4 必做）**：在目标主机或容器内执行 `python scripts/preflight_prod_upgrade.py --api-workers <预期API进程数> --out quality/reports/preflight_prod_<日期>.json`。脚本为纯只读（不写库、不迁移），核对：Alembic 基线版本、PG `max_connections` 与连接池预算公式、`TEST_USE_FAKE_REDIS` 是否为 `"0"`（真实 Redis）、`case_no` 重号冲突、审计链现状与链尾基线锚点。
   - 返回码：`BLOCK` 退出码 `2`（存在重号或池预算超限，**禁止继续升级**，先按报告提示处置）；`WARN`（例如历史存量审计分叉）默认退出码 `0` 但须人工记录基线锚点 `baseline_anchor.last_record_id` 后再继续；全部 PASS 退出码 `0`。
3. **拉取/替换代码并构建**：新版交付包解压到新目录（或 CI `deploy_prod.sh` 流程），复用原 `.env`；`docker compose ... build api`。
4. **数据库迁移**：`docker compose ... run --rm -T -e PYTHONPATH=/app api python -m alembic upgrade head`。R4 的 `0012` 迁移使用 PG11+ 元数据级默认值回填，不重写业务表行、不触发审计禁改触发器，秒级完成。
5. **重启与升级后验收**：`up -d api worker beat web` → `tenant_smoke.py` → 执行 `python scripts/verify_prod_r4.py --base-url http://127.0.0.1:<API端口> --out quality/reports/verify_prod_r4_<日期>.json`（核对 29 表 `tenant_id NOT NULL`、复合唯一约束、默认租户、ORM 运行期过滤探针、真实 Redis 配置与审计链）。任一强制项 `FAIL` 立即进入回滚。
   - **审计历史断点与增量验链**：若升级前预检已记录历史断点（`audit_chain_baseline=WARN`），升级后验收时同时跑严格全链与 `--after-id <预检基线last_record_id>` 增量段校验；也可通过 `GET /api/v1/audit/verify?after_id=<id>` 查询。全链历史结果如实保留，绝不以增量参数掩盖。

### 6.2 回滚规程（SLO ≤5 分钟）
- **代码回滚（默认路径，DB 保持当前版本）**：`git checkout <上一个稳定tag>` 或使用上一版镜像 tag 重启 `api/worker/beat`（`PREBUILT_IMAGE=<旧镜像>` 或 `docker compose up -d --no-deps --force-recreate api`）。通常 30–90 秒完成。
- **一键回滚脚本安全门禁（2026-12-29 加固，`ops/deploy/rollback_prod.sh`）**：
  - 必须显式设置目标环境确认：`CONFIRM_TARGET_ENV=staging ZJL_PROD_HOST=<staging主机> bash ops/deploy/rollback_prod.sh`；默认生产主机 `root@47.98.35.86` 仅允许 `CONFIRM_TARGET_ENV=prod`，未确认或环境不匹配立即退出码 1 且 **0 次 ssh**。
  - 恢复时同时拉起并等待 `api`、`worker`、`beat` 三服务健康（beat 兼容 `healthy` 或 `running` 判定，且 `docker-compose.prod.yml` 已补 beat healthcheck）；宿主机恢复后才做 nginx 与 Web 健康复核。
  - **默认保留 `releases/<ts>` 快照目录**（供二次回滚与事后审计），仅显式传 `--prune-snapshot` 才清理；回滚后将快照 `previous_sha`（或 `release.txt` git_sha）对齐写入 `releases/.current_sha` 并打印。
  - 脚本逻辑中**绝不包含数据库 `alembic downgrade`**；远端 `bash -s` 内所有外部命令均 `</dev/null` 重定向，避免外部命令吞吃后续脚本行导致半回滚。
  - 同理 `deploy_prod.sh` 要求匹配的 `CONFIRM_TARGET_ENV`（默认生产 host 必须为 `prod`）；`SKIP_TESTS=1` 或 `SKIP_BACKUP=1` 在非紧急场景一律拒绝，紧急变更须显式提供 `EMERGENCY_CHANGE_ID=<工单号>` 并打印醒目告警。
- **多租户迁移 `0012` 的数据库回退约束（重要）**：
  - 仅在业务允许丢弃“升级后新建的非 `default` 租户业务数据”时才执行 `alembic downgrade 0011_r3_evidence_portal`（downgrade 会删除各业务表 `tenant_id` 列并 drop `tenants` 表，且 `llm_usage_records.tenant_id` 被保留）。
  - **回退前强制预检 SQL**（若存在跨租户相同 `case_no` 或只想回退单所模式，必须先处理）：

    ```sql
    -- 非 default 租户业务数据清点
    SELECT 'cases' AS t, count(*) FROM cases WHERE tenant_id <> 'default'
    UNION ALL SELECT 'users', count(*) FROM users WHERE tenant_id <> 'default';
    -- 若 default 租户内与其他租户无重号冲突，但 downgrade 恢复全局唯一约束 uq_cases_case_no：
    -- 只要存在跨租户同号行就会恢复失败，必须先删除/改号非 default 行或改全库唯一编号。
    SELECT case_no FROM cases GROUP BY case_no HAVING count(*) > 1;
    ```
  - 执行顺序：停止外部写入（或停 `api`）→ `docker compose ... run --rm -T -e PYTHONPATH=/app api python -m alembic downgrade 0011_r3_evidence_portal` → 回滚代码 → 启动旧版 `api` → `GET /api/v1/health` 与 `tenant_smoke.py` 验证 → 超时未完成则按备份恢复（RTO ≤1h 兜底）。
  - **严禁**在有审计禁改触发器的表上通过手工 `UPDATE` 迁移归属列；审计哈希链为全局单链，回滚代码不影响已追加审计记录的哈希可验证性。

## 7. 开通计时记录与验收归档模板

| 阶段 | 计时口径 | 实测耗时（演练归档填写） |
|---|---|---|
| 交付包生成与 MANIFEST 校验 | 打包 zip + 解压逐文件 sha256 比对 | 见 `quality/reports/r4_02_clean_env_smoke_*.json` |
| 基础设施拉起 | postgres/redis/minio 至 healthy | 同上 |
| 镜像构建（分层缓存命中情况注明） | `zjl-api` build | 同上（合并于 `init_prod_host_total`） |
| 迁移 + RBAC/租户/账号初始化 + 知识种子 | `alembic upgrade head` → `seed` | 同上（合并于 `init_prod_host_total`） |
| 服务启动与冒烟通过 | `tenant_smoke.py` exit 0 | 同上 |
| 第二租户开通（脚本幂等 + 隔离验证） | `provision_tenant.py` 首次+重跑 + 双向隔离断言 | 同上 |

**与陌生 Linux 云主机的差异声明**：演练报告必须如实记录运行主机硬件、网络环境、是否命中本地镜像缓存。若演练机命中了预拉基础镜像或系统包缓存，应明确写出，不得将带缓存耗时直接宣称为“陌生裸机公网下载耗时”。1 人日（8 小时）预算中除脚本自动化耗时外，还包含：DNS/HTTPS 证书、真实 LLM/Embedding 联调、OCR 验证、支付商户联调、法务文本确认、培训与首案陪跑。

## 8. 报价模型与单位经济测算（R4-06 非外部依赖部分 / SPEC §7.4、SCALE-05）

提供可执行测算脚本 `scripts/unit_economics_r4.py`（纯标准库）：

```bash
python scripts/unit_economics_r4.py \
  --infra-monthly-cny 500 \
  --cases-per-month 60 \
  --llm-cost-per-case-cny 15
```

模型口径与约束：
- **成本底线（SPEC §7.4）**：单所/单租户直接成本（月 LLM 成本 = 单案 LLM 成本 × 月案件量 + 分摊基础设施月成本）占月订阅收入比例 **≤40%**（即毛利率 **≥60%**），脚本输出 `meets_40pct_cost_ceiling` 与 `max_cases_for_40pct_ceiling`（保持 40% 红线内的最大月案件量）。
- **单案成本取值**：上线前压测环境若使用 Mock 模型，LLM 成本为 0，**严禁把 Mock 0 成本当作真实报价依据**；生产或联调环境应从成本看板 `GET /api/v1/observability/cost/summary?group_by=case` 统计真实模型推理成本后，以“总成本 / 案件数”代入 `--llm-cost-per-case-cny`（跨模型兜底/重试已反映在明细成本中）。
- **基础设施分摊**：脚本默认按“单所独享一套实例”保守估算（`--infra-monthly-cny` 按目标云 ECS/带宽/对象存储账单填写）；多租户共享一套实例时，可将固定基础设施成本按租户数均摊后计入每个租户，模型公式不变。
- **三档套餐价格参数**：`--price-basic-annual`（≤10 人）、`--price-pro-annual`（≤30 人）、`--price-group-annual`（多所/集团）默认采用 SPEC §7.4 建议占位值（3.6 万 / 9.6 万 / 24 万年订阅），**仅作待商业验证的输入参数，非已定价承诺**；对外报价前须由商业团队确认实际价格参数覆盖默认值。
- **默认占位参数实测测算结论（脚本直跑）**：在 `infra_monthly=¥500/月`、`llm_cost_per_case=¥15`、`cases_per_month=60` 下，三档占位年订阅价（3.6 万 / 9.6 万 / 24 万，月收入 ¥3,000 / ¥8,000 / ¥20,000）对应直接成本 ¥1,400/月：成本占比分别为 **46.67%（basic 不满足 ≤40% 红线，`max_cases_for_40pct_ceiling=46.7`）**、**17.5%（pro 满足）**、**7.0%（group 满足）**。因此 basic 档若要达标，必须下调单案 LLM 成本（模型分级路由/缓存/批处理）、调整占位价格或收紧默认含案量；这是占位参数下的模型预警，最终定价须由 3 家试点实测单案成本复盘决定。
- **外部依赖边界**：SCALE-05 要求的“完成 3 家试点成本复盘”依赖 R4-05 真实试点运行数据，须在外部试点完成后基于真实月成本账单与案件量复盘回填。

### 8.1 部署容量与连接池配套参数（R4-03 实测约束）

配置 `API_WORKERS`（默认 2）与 `.env` 的 `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` 时必须满足：

`API_WORKERS × (DB_POOL_SIZE + DB_MAX_OVERFLOW) + Celery/脚本/管理连接余量 ≤ PG max_connections`

- 默认 2 个 API worker 配 `12+8=20` 连接/进程（合计 40）与 PG 默认 `max_connections=100` 兼容。
- 若扩至 4 个 API worker 并希望单进程池容纳 100 并发（池约 `20+10=30`），须将 PG `max_connections` 提至 ≥200（R4-03 实测 PG=100 时 100 并发报错率 9.87%，调至 300 后 0 错误）；生产限流/防重放依赖真实 Redis，务必保持 `TEST_USE_FAKE_REDIS=0`（模板与代码默认已为 0）。详细阈值见 `ops/SOP.md` 第五章。

### 8.2 LLM 网关并发约束与兜底链健康（2026-12-29 云知声真实接口实测）

- **模型并发上限必须匹配 Celery worker 并发**：若管道内 Agent 节点串行调用 LLM，Celery `worker --concurrency` 近似等于网关侧同时并发请求数（设置过高时客户端对 429 的退避重试会进一步放大网关拥塞）：
  - 云知声 `u2`：安全并发 **≤4**（实测并发 8 触发 14/16 个 HTTP 429、并发 16 全 429），worker 并发配 `u2` 时不得超过 4（生产默认 `--concurrency=2` 安全）。
  - 云知声 `u2-flash`：并发 32 实测 32/32 成功、零 429（吞吐 4.08 req/s，P95 5.42s），适合作为 LOW 档高并发模型；配该档时 worker concurrency 建议从 4–8 起步按 P95 调优。
  - 书生 intern-ai 网关实测 RPM 限流较紧（短时数次请求后出现 429），不宜直接当作高并发 LOW 主档或第一兜底。
- **推理 token 预算**：`u2-flash`/`u2` 复杂法律抽取自带 170–570 `reasoning_tokens`（计入输出 token）。生产代码默认不传小 `max_tokens`，勿人为把抽取节点压到 `max_tokens < 1536`（否则推理耗尽会导致 `finish=length` 空正文触发兜底）。非推理低延迟抽取可评估 `u2-med`（本次实测 reasoning_tokens=0、2.8s 且金额全对）。
- **上线前必查兜底与 Embedding 健康**（实测均发现过问题）：
  1. 一级/二级兜底若返回 `402 Insufficient balance` 即欠费失效，必须立即换可用节点并实跑验证（本机 `.env` 原一级兜底 antdigital 已 402 欠费，本地已切换为官方云知声 `u2-flash` / `u2` 双兜底；**生产服务器 `.env` 需在下次维护窗口同步排查 402 欠费项**）；
  2. `rag.embed()` 在生产无 Mock 回退：若 `/embeddings` 报 `剩余额度: ¥0` 或本地 Ollama 未启动，知识检索/向量化会直接抛 `EMBED_UNAVAILABLE`，上线验收必须单独实测一次向量接口而非只看聊天接口；
  3. Windows 本机调试 Celery 不要用默认 `prefork`（billiard 报 `WinError 6`），加 `-P threads` 或 `-P solo`；Linux 容器生产保持默认 prefork。
- **环境模板基线（2026-12-29 D0-03 对齐）**：`.env.example` 与 `ops/deploy/env.tenant.example` 已覆盖 `Settings.model_fields` 100% 字段（含 `CELERY_PREFETCH_MULTIPLIER=8`），默认模型改为云知声 `u2-flash`/`u2-med`/`u2`（`https://maas-api.unisound.com/v1`）与硅基流动向量 `BAAI/bge-m3`（`https://api.siliconflow.cn/v1`，1024 维），不含 `antdigital`/`minekuai`/`glm-4-*`/`embedding-3` 欠费或过时默认。
- **LLM 日 token 预算与 fail-closed 护栏（SPEC SEC-04 / DS-03）**：
  - `LLM_DAILY_TOKEN_BUDGET`（默认 `2000000`，`0` 表示不启用预算上限）：当 Redis 计数达到上限时，在任何 HTTP 请求发出前抛 `DomainError(code="LLM_BUDGET_EXCEEDED")`。
  - Redis 读取异常时默认 `LLM_BUDGET_FAIL_CLOSED=false`：打印 `llm_budget_redis_unavailable_fail_open` warning 并放行（兼容本地开发/测试，存在超支风险）。
  - **生产建议**：在确认 Redis 高可用与告警接入后，设置非零 `LLM_DAILY_TOKEN_BUDGET` 且 `LLM_BUDGET_FAIL_CLOSED=true`——此时 Redis 异常将抛 `LLM_BUDGET_UNAVAILABLE` 拒绝调用（fail-closed 防超支）。
- **整案排队预校准压测入口与定容纪律（D0-08 / R4-03 预研，2026-12-29 本机实测）**：
  - 复现命令：`python scripts/load_test_r4.py --mode pipeline --concurrency-tiers 2,4,8 --pipeline-cases 8 --pipeline-accounts 8 --json-out quality/reports/pipeline_load_precalib_<date>.json --md-out quality/reports/pipeline_load_precalib_<date>.md`。脚本自建临时 Docker Compose 隔离栈（PG/pgvector + Redis + MinIO + API + Worker），全部 5 个容器 cgroup 配额合计实测 **4.0 CPU / 8192 MiB**（Docker inspect 逐档验证），通过 HTTP `POST /workbench/cases/start`（`level=internal`）投递合成民商事纠纷，绝不直插业务库建案，结束后 `down -v` 销毁临时卷与目录。真实模型 LOW=`u2-flash`、MID=`u2-med`、HIGH=`u2`、兜底 `u2-flash`，向量 `BAAI/bge-m3`（内嵌无 Mock 分支的 HTTP embed，知识种子 1,234 块零 Mock 回退）。
  - 本机预校准结果（证据：`quality/reports/pipeline_load_precalib_20261229.json` 与 `.md`）：worker concurrency 2/4/8 到达 `lawyer_desk` 成功率分别为 **87.5%（7/8）/ 62.5%（5/8）/ 50.0%（4/8）**，入队→终审暂停 P50/P95（仅到达样本）为 **346.56/501.23s、213.65/255.82s、109.06/165.18s**，未到达案均为 `degraded_to_human`；应用层 API HTTP 429 与模型网关 HTTP 429 均为 **0**（各档 chat 响应 61/62/64 次均 200；并发 4 发生 1 次非 429 主网关失败由 `u2-flash` 兜底成功）；模型 LLM `mock=true` 全为 **0**。Celery 到达数与 PG `LawyerDeskAgent` 成功案件数三档全部一致。
  - **生产定容红线**：① 高并发档 P50 下降主要源于到达样本减少的幸存者偏差，严禁把“并发 8 P50 更短”解读为高并发加速，必须同时看到达率与 `all_tasks_settled_seconds`；② `CELERY_PREFETCH_MULTIPLIER=1` 下 concurrency=8 会把 8 案立即拉进 worker `unacked`（`LLEN` 峰值 0 但 `unacked` 峰值 8），容量看板必须同时监控 broker `LLEN` 与 worker `active/unacked`；③ 生产 worker 并发配 `u2` HIGH 仍建议保守（默认 2，调整前必须在目标 Linux 4C8G 机复测），并关注降级率而非只看时延；④ 后续正式压测应把每案 checkpoint `degrade_reason` 导出持久化，定位 `degraded_to_human` 的具体门禁子项。
