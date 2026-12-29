# V3.0 R1 上线收官操作手册（Runbook）

> 对应规格：`docs/upgrade/SPEC_V3.0.md` R1 / OPS-01~05 / LAW-01
> 对应清单：`docs/upgrade/TODO_V3.0.md` R1-01 ~ R1-11
> 基线：commit `5877793`（2026-12-28）
> 原则：**每一步先备份、可回滚、有验收证据；不在未备份时迁移；涉密与公域边界不变。**

---

## 0. 角色与前置条件

| 角色 | 职责 |
|---|---|
| 发布负责人（工程师） | 本机执行脚本、记录证据、异常时回滚 |
| 运维/云账号持有人 | 4C8G 实例升级/新建、DNS/弹性 IP、异地对象存储、SSH |
| 业务/合规负责人 | 知识发布策略确认、双人复核账号与排班 |
| 验收人 | 对照本手册逐项勾选并归档 |

前置决策（需在动手前确认，写入发布记录）：

1. 生产目标规格 4C8G（推荐新建 4C8G 主机；旧的 2C2G 主机转为 staging；若只能原地升配，则 staging 使用新购小规格或本机 compose）。
2. 知识发布策略：默认按 V3.0 LAW-01 执行——国家法律法规数据库等官方源/人工校对基线直接发布；北大法宝采集的新条目入 `draft`，经运营复核后发布。
3. 异地备份凭据（对象存储）已就绪；若未就绪，使用加密 rsync 到第二介质/第二机房的过渡方案，并记录到期日。
4. 本机已安装 Git Bash + Node/npm + `.venv`；本机可 SSH 到生产（密钥登录，`BatchMode=yes`）。

> 说明：`ops/deploy/deploy_prod.sh` 已更新为「预检 → 快照 → 同步 → 重建镜像 → 备份 DB → 迁移 → 重启 → 健康检查 → 发布元数据」；`rollout_kb_prod.sh` 负责知识库备份、迁移、种子、向量重建与核验。

---

## 1. R1-01 生产 4C8G 与 staging 分层

### 1.1 生产升级（推荐：新建 4C8G 主机切换）

1. 在云控制台为当前 2C2G 生产机制作**系统盘快照**与备份（记录快照 ID）。
2. 新建 4C8G 实例（同地域/同 VPC/同安全组，安装 Docker + compose + rclone）。
3. 在新机安装部署目录 `/opt/zjl-law-firm`，从旧机迁移（保持 600 权限，不落 git）：
   - `.env`
   - `docker-compose.prod.yml`、`ops/`、`infra/`
   - 数据卷：`docker volume` 或数据库备份 + MinIO 数据 + Redis 可不迁（缓存可重建）
4. 推荐迁移用逻辑备份：在旧机执行 `bash ops/backup/backup_prod.sh`，将最新 `zjl_law`/`zjl_audit` 备份与 MinIO 数据/配置复制到新机并恢复；恢复后先核对表数量与审计链。
5. 切换流量（DNS/弹性 IP）前，在新机用临时 hosts/端口验证健康检查与登录页。
6. 切换后确认公网 `https://dash.opcopcos.cn/api/v1/health` 返回 `"status":"ok"`，并执行 `bash ops/deploy/smoke_prod.sh`。
7. 旧 2C2G 保留为 **staging**（见 1.2），不要立即释放。

> 若选择原地升配：先在云控制台停机快照 → 变配 4C8G → 启动；staging 另建独立小主机或本机 compose（不能与生产同机共享端口/卷）。

### 1.2 staging 环境

在旧机（或独立主机）使用独立目录 `/opt/zjl-law-staging` 运行同一 compose：

1. 复制生产目录结构（代码通过发布脚本同步；`.env` 单独准备）。
2. staging 配置必须与生产隔离：
   - `ENV=staging`
   - `ALIPAY_SANDBOX=true`，支付走 mock（不要使用正式商户密钥）
   - `PUBLIC_BASE_URL` 指向 staging 域名/地址
   - LLM/embedding 可使用与生产相同的测试额度，但预算单独设置低上限
   - 数据库/Redis/MinIO 使用该机独立卷与独立数据目录（不复用生产卷）
3. 启动后执行迁移与种子（可用同一套脚本，命令中把 `ZJL_PROD_HOST`/`ZJL_PROD_DIR`/`ZJL_HEALTH_URL` 指向 staging）：
   ```bash
   ZJL_PROD_HOST=root@<staging-ip> ZJL_PROD_DIR=/opt/zjl-law-staging \
   ZJL_HEALTH_URL=https://<staging-domain>/api/v1/health \
   ZJL_TARGET_ENV=staging CONFIRM_TARGET_ENV=staging \
     bash ops/deploy/deploy_prod.sh
   ```
4. 在 staging 跑冒烟：`bash ops/deploy/smoke_prod.sh`（设置同样环境变量）并记录结果。
5. 验收证据：staging 健康检查返回 `"env":"staging"`；支付为 mock；数据库无生产连接。

---

## 2. R1-02 发布快照、回滚与演练

发布前确认：

1. 本机预检：在 **Git Bash** 内执行 `bash ops/deploy/preflight.sh` 全通过；若从 Windows PowerShell 启动，用 `& 'C:\Program Files\Git\bin\bash.exe' ops/deploy/preflight.sh`（PowerShell 直接敲 `bash` 可能落到未安装发行版的 WSL）。
2. 前端为最新构建：`cd frontend && npm run build`（或发布时 `BUILD_FRONTEND=1`）。
3. 单元测试基线：`.venv/Scripts/python.exe -m pytest tests/unit -q`（Windows Git Bash）或 `.venv/bin/python -m pytest tests/unit -q`。

正式发布：

```bash
BUILD_FRONTEND=1 CONFIRM_TARGET_ENV=prod bash ops/deploy/deploy_prod.sh
```

脚本会：
- 在 `releases/<时间戳>/` 保存上一版镜像 tag、代码/静态产物快照、`previous_sha`；
- 发布前自动执行 `ops/backup/backup_prod.sh`（非紧急禁止 `SKIP_BACKUP=1`/`SKIP_TESTS=1`，紧急变更须显式附 `EMERGENCY_CHANGE_ID=<工单号>`）；
- 在 `docker compose run --rm --no-deps api alembic upgrade head` 执行迁移；迁移失败时旧容器仍在线；
- 重启 api/worker、重载 nginx、等待 healthy、校验公网健康；
- 更新 `releases/.current_sha` 与 `release.txt`。

回滚演练（需安排窗口）：

```bash
CONFIRM_TARGET_ENV=prod bash ops/deploy/rollback_prod.sh   # staging 演练则用 CONFIRM_TARGET_ENV=staging ZJL_TARGET_ENV=staging
```

注意：
- 回滚**不会自动 downgrade 数据库迁移**。本机一次性 PG16 演练已验证 `0005 → 0009` 升级、`0009 → 0005` 降级、再升级均通过，`origin/master`（`5877793`）旧 ORM 在新库上读写与默认值正常（证据：`quality/reports/migration_rollback_20261228.md`）。
- **回滚到旧镜像后禁止在旧容器内执行 `alembic current` / `alembic upgrade`**：数据库版本号（0006–0009）不在旧镜像的迁移脚本目录中，会报 `Can't locate revision`。需要查询库版本时执行 `docker exec <postgres容器> psql -U postgres -d zjl_law -c 'SELECT version_num FROM alembic_version;'`。
- 回滚顺序已改为：先切回旧镜像并确认 HTTP 健康（失败不动宿主代码），再清理宿主受管代码目录并恢复完整快照（含 `alembic/`、`alembic.ini`），成功后消费本次快照。
- 迁移漂移校验 `alembic check` 当前因历史索引命名/timestamptz 对比差异会失败，**不要把它作为发布窗口临时门禁**；后续单独迁移收敛。
- Cookie 会话（R2-05）与 MFA（R2-04）上线后，回滚到旧密码/令牌认证时前端静态文件会随快照一起回退，需提示用户重新登录。
- 若迁移破坏业务语义或数据，按 `ops/backup/drill_restore.sh` 与备份恢复流程执行（需维护窗口）。回滚完成后检查 `smoke_prod.sh`，并记录回滚耗时（目标 ≤5 分钟）。

验收证据：`releases/` 下快照存在；`release.txt` 含 git sha/时间；回滚演练记录归档。

---

## 3. R1-03/04/05/06 知识库生产上线与核验

### 3.1 首次上线（部署完成后执行）

前置：`.env` 已配置真实 embedding 端点（`LLM_EMBED_*` / 兼容配置），生产 `ENV=production`，预算足够；已走完第 2 节发布（含 `0005–0009` 迁移与 T-16 前端）。

```bash
bash ops/deploy/rollout_kb_prod.sh
```

默认参数：
- `COMMERCIAL_DRAFT=1`：北大法宝采集的新法条/判例入 `draft`（V3.0 LAW-01）；
- `REBUILD_EMBEDDINGS=1`：首次上线强制重建全部向量块，确保向量空间一致（禁止与旧 Mock/其他模型混用）。

脚本会依次执行：备份 → `alembic upgrade head` → 种子 dry-run → 种子导入与向量重建 → `python -m backend.app.knowledge.verify_rollout --sample 20` → 健康检查；核验输出归档到 `quality/reports/kb_rollout_<时间戳>.txt`。

若生产暂未配置真实 embedding 端点：**先不要执行种子/向量重建**，先完成配置并验证 `embed()` 返回真实向量（非 `mock_embed`），否则会污染检索空间。

### 3.2 种子与发布策略（LAW-01）

- 官方源（国家法律法规数据库）与人工校对基线：新条目直接 `published`，检索可用；每条带来源 URL/生效日期/版本/原文哈希。
- 北大法宝来源新条目：新条目写 `draft`；**草稿不会进入检索、引用核验、RAG 与模板生成**（已有发布守卫与单测）。
- 复核流程：运营编辑在 `/admin/kb` 中核对法名/条号/正文/时效/来源链接 → 提交复核 → 另一账号复核通过 → 发布（触发向量重建/更新）。编辑人与复核人必须不同。
- 若业务确认 `COMMERCIAL_DRAFT=0`（仅允许按官方预置基线策略上线），需在发布记录中写明决策人与依据，否则保持默认 1。

### 3.3 生产验收操作

1. 打开 `https://dash.opcopcos.cn/admin/kb`，使用管理员账号完成一次：
   - 查看法规列表/筛选状态；新增或编辑草稿 → 提交 → 检查自审拦截（同账号复核应被拒绝）；
   - 用另一账号复核通过 → 发布；对一个模板执行版本回滚；
   - 查看变更日志和审计记录。
2. 查看 `quality/reports/kb_rollout_*.txt`：`verify_rollout` 必须 `RESULT: PASS`（规模阈值、检索守卫、20 条引用抽样全部通过；草稿提示为 WARN）。
3. 如 `verify_rollout` 提示草稿条目数量较多（法宝法条/判例），安排运营与复核人按排期审核发布；未发布条目不参与推理，不影响现有官方基线能力。
4. 记录：抽查 20 条引用对应的法名、条号、来源链接与核验结果（报告已自动保存）。

---

## 4. R1-07 异地备份与恢复演练

1. 生产主机若已有 rclone 配置，在 `.env` 增加 `ZJL_BACKUP_REMOTE=oss:zjl-backup`（按实际远端名）；没有对象存储凭据时，使用加密 `rsync` 到第二主机/第二磁盘作为过渡，并在发布记录写明到期日。
2. 在生产主机验证备份脚本：
   ```bash
   cd /opt/zjl-law-firm && bash ops/backup/backup_prod.sh
   ```
   检查 `backups/` 生成 `zjl_law_*.sql.gz`、`zjl_audit_*.sql.gz`、`SHA256_*.txt`，`gzip -t` 与 `sha256sum -c` 通过。
3. 确认 crontab/systemd timer：每日 02:00 执行备份；每周执行一次异地同步（如使用 rclone 可在备份脚本内执行）；每月执行恢复演练：
   ```bash
   bash ops/backup/drill_restore.sh zjl_law
   bash ops/backup/drill_restore.sh zjl_audit
   ```
   演练报告归档到 `quality/reports/backup_drill_YYYYMMDD.md`（记录备份时间、校验、表数量、审计条数、结论）。
4. 验收：连续 7 日备份存在且校验通过；至少一次恢复演练 `intact` 通过；备份脚本不会备份 `.env` 明文到不可控位置（异地 `.env` 需单独加密保管）。

---

## 5. R1-08 CI 门禁与自托管 runner 备用通道

1. 仓库 `master` 分支启用分支保护（要求 PR + 状态检查通过；至少包含 lint、unit-test、integration-test、security-scan）。
2. 若 GitHub Actions 计费仍未恢复：
   - 在可访问仓库且可 SSH 到生产的自托管 runner 上安装 GitHub Actions runner（标签如 `self-hosted,zjl`），新增简化 workflow 指向 `runs-on: [self-hosted, zjl]`，执行 `bash ops/ci/gate.sh`；
   - 或将 `ops/ci/gate.sh` 作为发布前硬门禁：任何发布前必须本地/runner 通过，并把输出/commit SHA 归档 `quality/reports/ci_gate_<sha>.txt`。
3. 本地跑门禁：
   ```bash
   bash ops/ci/gate.sh
   ```
   （需要 `pip install pip-audit`；集成测试设置 `RUN_INTEGRATION=1` 且基础设施就绪）。
4. 注入验证：故意提交一个 lint 错误/失败单测/漏洞依赖，确认门禁阻断后恢复。
5. 验收证据：门禁按 commit SHA 可检索；分支保护配置截图/导出。

---

## 6. R1-09 告警与事故演练

1. 确认生产 cron 已安装监控（每分钟）：
   ```cron
   * * * * * /opt/zjl-law-firm/ops/monitor/check_prod.sh >> /var/log/zjl-monitor.log 2>&1
   ```
   并在 `.env` 配置 `ALERT_WEBHOOK_URL`（企业微信/钉钉等）。
2. 停服演练（窗口内）：临时停止 `zjl-api` 或使公网健康检查失败，确认 **5 分钟内**收到告警；恢复服务后确认告警去重生效（`/var/lib/zjl-monitor/last_hash` 更新）。
3. 高内存/高磁盘阈值演练：临时调低阈值或造压验证告警触发；演练后恢复阈值。
4. 发布/回滚演练按第 2 节完成并记录耗时。
5. 建立 `ops/postmortems/` 目录与事故模板；在日历登记季度演练。验收：告警日志、演练记录、模板文件存在。

---

## 7. R1-10/R1-11 验收与仓库卫生

1. 更新 `docs/upgrade/TODO_V3.0.md` 中 R1 各项状态与证据链接；更新 `README.md` 进度快照（部署版本、知识库核验结果、staging/备份/CI 状态）。
2. 清理与核对：
   - 检查 `git status`；确认无临时/测试产物误入库（如 `quality/sample_law.docx` 等按需归档或删除）；
   - `.env.example` 已补齐配置项（分档网关、embedding、预算、支付宝、签章等）；
   - `ops/SOP.md` 路径与实际脚本一致。
3. R1 验收会：逐项确认退出标准，记录未关闭项 owner 与截止日。

---

## 8. 一键检查清单（发布当天）

- [ ] 生产机快照/备份已完成，发布窗口已通知
- [ ] `bash ops/deploy/preflight.sh` 通过；单测 191+ 通过
- [ ] `BUILD_FRONTEND=1 CONFIRM_TARGET_ENV=prod bash ops/deploy/deploy_prod.sh` 成功（含迁移 0005、备份）
- [ ] `bash ops/deploy/smoke_prod.sh` 通过
- [ ] `bash ops/deploy/rollout_kb_prod.sh` 通过，报告 `RESULT: PASS` 已归档
- [ ] `/admin/kb` 浏览器端双人复核实操完成并留审计
- [ ] 异地备份已启用/降级方案已记录；恢复演练已排期
- [ ] CI 门禁（Actions 或自托管 gate）按当前 commit 通过
- [ ] 监控告警演练完成；`ops/postmortems/` 模板已建
- [ ] `TODO_V3.0.md`/`README.md` 已更新证据与状态
