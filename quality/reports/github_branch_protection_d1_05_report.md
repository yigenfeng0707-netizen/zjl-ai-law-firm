# D1-05 GitHub `master` 分支保护强制 CI 6 项检查 —— 验收证据报告

- 任务：`D1-05`（SPEC_DELIVERY DS-05 / OPS-04；V3.0 映射 R1-08）；解锁外部依赖 `EXT-05`
- 执行日期：2026-12-29（UTC 15:05–15:20 / 北京时间 23:05–23:20）
- 执行环境：GitHub 云端仓库 `yigenfeng0707-netizen/zjl-ai-law-firm`（非 staging / 非生产主机；不涉及任何业务主机与密钥）
- 执行端：本机 `gh` CLI（登录账号 `yigenfeng0707-netizen`，仓库 admin）+ GitHub REST API
- 默认分支：`master`
- 证据文件（均在本目录）：
  - `github_branch_protection.json`：验收后实时导出的分支保护配置（`gh api .../branches/master/protection`，退出码 0）
  - `github_branch_protection_before_d1_05.json`：变更前配置快照
  - `github_branch_protection_probe.json`：负向验证结构化结果（`negative_pr_verified.passed=true`）
  - `github_branch_protection_api_log.json`：探测阶段 GitHub API 调用日志（时间 / 方法 / 路径 / HTTP 状态）

## 1. 配置结论（验收硬指标对照）

| 硬指标 | 实测值（`github_branch_protection.json`） | 结论 |
|---|---|---|
| `required_status_checks.strict == true` | `true` | 通过 |
| contexts 覆盖 6 项 | `lint`、`unit-test`、`security-scan`、`integration-test`、`build`、`e2e`（app_id 15368 = GitHub Actions） | 通过 |
| 管理员同样受保护 | `enforce_admins.enabled == true`（变更前为 `false`） | 通过 |
| 禁止强推 / 删除 | `allow_force_pushes=false`、`allow_deletions=false` | 通过 |
| 对话解决要求 | `required_conversation_resolution=true` | 保持 |

## 2. 变更前后对比

| 项 | 变更前（`*_before_d1_05.json`） | 变更后（`github_branch_protection.json`） |
|---|---|---|
| `strict` | `false` | `true` |
| `enforce_admins` | `false` | `true` |
| contexts | 6 项（已存在） | 6 项（不变） |
| `allow_force_pushes` / `allow_deletions` | `false` / `false` | `false` / `false` |

## 3. 负向验证（故意失败提交 → merge 被阻断）

### 3.1 第一次探测（真实事故，如实披露）

在 `enforce_admins=false` 状态下，用测试分支 `test/d1-05-branch-protection-block`（commit `87755e3b31dba465a59624504e483423bf927d06`，新增 `backend/_d105_protection_probe.py` 单行文件以触发 `lint` 失败）发起 PR #1。管理员账号经 `PUT /repos/.../pulls/1/merge` 调用时 **返回 200 "Pull Request successfully merged"**（`github_branch_protection_api_log.json` 15:09:54Z / 15:10:12Z 两条），PR #1 于 `2026-12-29T15:09:56Z` 合入 `master`。

- 结论：`enforce_admins=false` 时管理员可绕过失败的必要检查，保护形同虚设；这同时证明 `enforce_admins=true` 是必需配置。
- 处置：未改写历史（未强推），立即开启 `enforce_admins=true`；新建分支 `fix/revert-d105-probe`（commit `0f88ad811b8a90c5da2c3505240b4dfebd97100b`）删除探测文件，经 PR #3 走完整受保护流程合并。

### 3.2 回滚（PR #3，受保护流程正向验证）

- PR #3 CI run [`52549713302`](https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52549713302)：`lint`、`unit-test`、`security-scan`、`integration-test`、`e2e` 全部 `success`，`build` 为 `skipped`（CI 配置在 PR 事件下跳过该 job，GitHub 将 skipped 的必要检查视为满足）；`mergeStateStatus=CLEAN`。
- PR #3 于 `2026-12-29T15:20:08Z` 合并，merge commit `714344121c8d1c7ea684e3a8b0b4a1f77074b60e`，临时分支已删除。
- 合并后 `git ls-tree -r HEAD | grep -c _d105_protection_probe` = **0**，`master` 工作树已无探测文件（历史中保留 `87755e3` 的加入与 `0f88ad8` 的删除，未强推改写）。

### 3.3 第二次探测（正式负向验证，PR #2）

在 `strict=true` + `enforce_admins=true` 生效后，用测试分支 `test/d1-05-protection-block-verify`（commit `31dbadcd4aeafa775d43f2bbb2838cd608ab4264`，故意 `lint` 失败）发起 PR #2：

| 观测项 | 实测值 |
|---|---|
| CI run | `52549360667`，结论 `failure`（`lint` 失败） |
| merge API 阶段①（检查未完成） | HTTP **405**，`6 of 6 required status checks have not succeeded: 5 expected.` |
| merge API 阶段②（lint 失败后） | HTTP **405**，`Required status check "lint" is failing.`，`mergeable_state=blocked` |
| PR 终态 | `closed`，`merged=false`（未合入） |
| 测试分支清理 | `DELETE /git/refs/heads/test/d1-05-branch-protection-block` → 204；回查 → **404** |
| 结构化结论 | `github_branch_protection_probe.json` → `negative_pr_verified.passed = true` |

> 说明：PR #2 为“检查未通过即不可合并”的接口级阻断记录（`mergeable_state=blocked` + HTTP 405 + 合并按钮不可用的等价 API 证据），未额外截取浏览器截图；如需 UI 截图可在后续复测时补充，不改变阻断结论。

## 4. 诚实边界与遗留

1. 本次为仓库侧配置与 API 级负向验证，未在浏览器中人工点击合并按钮；阻断依据为 GitHub 官方 merge API 的 405 与 `mergeable_state=blocked`。
2. `strict=true` 要求 PR 分支与 `master` 保持最新；`build` job 在 PR 上为 `skipped`，若后续调整 CI 触发条件需同步核对 6 项 required context 名称不变（否则保护会因 context 缺失而永久 pending）。
3. 事故影响面：仅 `master` 短暂多出一个 1 行探测文件（`87755e3`），未触发任何生产部署（该时段无生产发布任务）；已通过 PR #3 回滚。
4. 自此 `master` 的每一次变更（含文档/证据入库）均须走 PR 且 6 项检查通过；管理员亦不可直推或强推。
5. 本报告及配套 JSON 不含任何 token / 密钥；`gh` 凭据仅存于本机 keyring。

## 5. 验收判定

- `D1-05`：**通过**（配置 `strict=true` + 6 contexts + `enforce_admins=true`；负向 PR #2 被 405 阻断且未合并，测试分支已清理）。
- `EXT-05`：**已解锁**（分支保护配置导出 JSON + 失败 PR 阻断记录已归档）。
- `G1` 外部解锁 Gate：仍为未通过（D1-01~D1-04、D1-06~D1-08 尚未全部完成）。

## 6. 证据入库与 CI 绑定（含退出码）

| 项 | 值 |
|---|---|
| 证据与 TODO 更新 commit | `d1c5e04`（PR #4，分支 `docs/d1-05-evidence`） |
| PR #4 CI run | `52551414269`：`lint`、`security-scan`、`unit-test`、`e2e`、`integration-test` 均 `success`；`build` 为 `skipped`（PR 事件按 CI 配置跳过） |
| PR #4 合并 commit | `971979d`（`2026-12-29T15:25:58Z` 合并，分支已删除） |
| `master` push CI（`971979d`） | run `52552146113`：`lint`/`unit-test`/`e2e`/`security-scan`/`integration-test`/`build` 6 项全部 `success` |
| `master` push CI（回滚合并 `7143441`） | run `52551029958`：`success`；同 commit 触发的 ModelScope Studio 部署 run `52551030113`：`success` |
| 本地命令退出码 | `gh api .../protection` 0；`gh pr merge 3` 0；`gh pr merge 4` 0；`gh run watch 52552146113 --exit-status` 0；`git ls-tree` 探测文件计数 0 |
