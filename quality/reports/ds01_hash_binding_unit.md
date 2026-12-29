# DS-01 终稿哈希唯一真源 — 单元测试与绑定证据

- 生成时间：2026-12-29 12:20:39 +0800
- 代码与测试提交（已推送 origin/master 且 CI 6/6 全绿）：`034d2967a86ee8eed594533ebeb8f7761895a227`
- CI Run：`52446447476`（https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52446447476），lint / unit-test / security-scan / integration-test / build / e2e 全部 success。
- 本地全量单测（该提交实测）：`291 passed`（含新增 6 个 DS-01/D0-02 用例），`--cov-fail-under=70` 实测总覆盖率 **83.99%**，`ruff check` 与 `ruff format --check` 通过。

## DS-01 八项断言映射（全部来自真实 pytest / HTTP TestClient / MemorySaver 编排 / SQLite DB 结果）

| 断言 | 覆盖测试用例 | 结果 |
|---|---|---|
| 断言1 暂停时未交付（delivery_id 未生成、DeliveryAgent 未运行、case.status 非 delivered） | `test_01_interrupt_then_approve_portal_visibility_tamper_and_audit` | PASS |
| 断言2 approve 后交付成功（delivered=True、delivery_id 非空、16 个 Agent 覆盖） | `test_01_interrupt_then_approve_portal_visibility_tamper_and_audit` | PASS |
| 断言3 门户终稿哈希与律师终审绑定哈希一致（门户 content_sha256 == 绑定哈希，且关联 delivery_id） | `test_01_interrupt_then_approve_portal_visibility_tamper_and_audit` | PASS |
| 断言4 审后改稿再带旧哈希 approve 拒绝（409 FINAL_HASH_MISMATCH）且不 resume | `test_02_edit_after_finalize_with_old_hash_rejected_409_no_resume` | PASS |
| 断言5 篡改工作稿后哈希失配，门户拒绝返回（列表为空、详情 404） | `test_01_interrupt_then_approve_portal_visibility_tamper_and_audit` | PASS |
| 断言6 门禁未过或 lawyer.action=rejected 不产 delivery_id | `test_05_reject_flow_and_comments_required / test_06_gate_not_passed_rejects_approve_and_delivery_agent_refuses_wrong_lock` | PASS |
| 断言7 驳回意见为空抛 COMMENTS_REQUIRED | `test_05_reject_flow_and_comments_required` | PASS |
| 断言8 审计记录齐全且 verify_chain ok=True、broken=[] | `test_01 / test_05（write_audit LAWYER_APPROVED / DELIVERY_FINALIZED / DOC_WS_FINALIZE + verify_chain）` | PASS |

## 关键实测行为补充

- `POST /api/v1/workbench/cases/{id}/approve` 对 `action=approved` 比对 `expected_content_sha256` 与当前候选终稿哈希（工作台最新稿或图谱 `draft_result`）；不一致返回 `409 FINAL_HASH_MISMATCH`，写审计 `LAWYER_APPROVE_REJECTED_HASH_MISMATCH` 后 `db.rollback()`，LangGraph `invoke` 调用次数实测为 0。
- 生产环境（`is_production=True`）未传 `expected_content_sha256` 抛 `400 EXPECTED_HASH_REQUIRED`；非生产未传兼容放行但返回 `warnings` 提示，同时通过创建/锁定 `DocumentWorkspace(status=finalized)` 绑定版本快照与终稿哈希。
- `gate_result.passed=false` 时 `/approve` 抛 `400 GATE_NOT_PASSED` 且不 resume；`action=rejected` 且批注为空抛 `400 COMMENTS_REQUIRED`，带批注驳回进入 `human_degrade`（`case_status=blocked`、无 `delivery_id`）。
- `DeliveryAgent` 优先读取 `workspace_id` 对应 `status=finalized` 且 `content_sha256 == final_content_sha256 == sha256(content)` 的终稿，并在锁哈希与锁定哈希不一致时抛错（绝不回退旧草稿）；`CaseOpsAgent` 将案件置 `delivered`。
- 前端 `CaseDetail.tsx` 已同步在批准时携带详情接口返回的 `content_sha256`（待审内容真实哈希），批准成功后自动刷新案件状态并展示 warnings。
