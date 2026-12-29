# DS-01 终稿哈希唯一真源交付报告

- 交付时间：2026-12-29 12:20:39 +0800
- 收口代码提交：`034d2967a86ee8eed594533ebeb8f7761895a227`（分支 `origin/master`）
- CI 证据：GitHub Actions run `52446447476`（https://github.com/yigenfeng0707-netizen/zjl-ai-law-firm/actions/runs/52446447476），6/6 状态检查 `success`
- 本地验证：`pytest tests/unit -m unit --cov-fail-under=70` → 291 passed，覆盖率 83.99%；新增 `tests/unit/test_ds01_delivery_binding.py`（6 个用例全过）
- 详细单测与逐断言映射报告：`quality/reports/ds01_hash_binding_unit.md`
- 端到端证据：`quality/reports/ds01_e2e_evidence.json`

## 覆盖范围

1. 审批入口 `/workbench/cases/{case_id}/approve` 增加 `expected_content_sha256`（生产必填、非生产警告兼容）与 `GATE_NOT_PASSED` 门禁拒绝；哈希不匹配 `409 FINAL_HASH_MISMATCH` 且不触发 LangGraph resume（审计留痕 `LAWYER_APPROVE_REJECTED_HASH_MISMATCH`）。
2. `approve` 在同一事务锁定 `DocumentWorkspace` 为 `finalized`（同步 `final_content_sha256`、`content_sha256` 与 `DocumentVersion` 快照），将 `workspace_id` / `final_version_id` / `final_content_sha256` 随 `lawyer_decision` 注入 resume state。
3. `DeliveryAgent` 只消费已锁定且哈希自洽的终稿（校验 `sha256(content) == content_sha256 == final_content_sha256`），输出 `content_sha256` 与 `doc_version_id`；锁哈希失效抛错拒绝，绝不回退旧草稿。
4. `CaseOpsAgent` 维持交付后 `case.status=delivered`；`portal.py` 文书查询要求 `final_content_sha256` 非空且正文哈希自洽，返回 `content_sha256` 与关联 `delivery_id`。
5. 前端律师终审页批准时自动带上当前查看内容的 `content_sha256` 并刷新交付状态与 warnings。

## 硬结论行（SPEC §5.2）

终稿哈希唯一真源：断言全部通过，报告 docs/upgrade/DS-01-report.md
