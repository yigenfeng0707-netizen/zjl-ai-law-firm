# -*- coding: utf-8 -*-
"""从 checkpoint 恢复已暂停的案件（律师终审 → 交付），验证断点续跑"""
import sys

sys.path.insert(0, ".")

from langgraph.types import Command

from orchestrator.graph import get_compiled_graph

CASE_ID = sys.argv[1] if len(sys.argv) > 1 else "case_9669d02e4aec41cebca71da50ee90791"
DECISION = {
    "action": "approved",
    "comments": "事实清楚、溯源完整、门禁全过，同意交付",
    "reviewer_id": "usr_e2e_lawyer",
}

compiled = get_compiled_graph()
config = {"configurable": {"thread_id": f"case-{CASE_ID}"}}

# 恢复执行（模拟服务重启后从 PG checkpoint 续跑）
result = compiled.invoke(Command(resume=DECISION), config=config)

print("=== 恢复完成 ===")
print("agents_done:", result.get("agents_done"))
lawyer = result.get("lawyer_result") or {}
print("lawyer action:", lawyer.get("action"), "| reviewer:", lawyer.get("reviewer_id"))
delivery = result.get("delivery_result") or {}
print("delivery_id:", delivery.get("delivery_id"))
print("case_status:", (result.get("caseops_result") or {}).get("case_status"))
print("bill:", (result.get("finance_result") or {}).get("bill_amount"), "CNY")
print("learning stored:", (result.get("learning_result") or {}).get("stored"))
