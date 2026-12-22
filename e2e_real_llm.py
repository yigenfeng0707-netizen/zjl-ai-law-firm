# -*- coding: utf-8 -*-
"""真实 LLM 端到端管道验证：劳动合同纠纷案 → 16 Agent → 律师终审 interrupt → 交付"""
import json
import sys
import time

sys.path.insert(0, ".")

from backend.app.db.session import get_session_sync
from backend.app.models import Case, Client, User
from backend.app.core.utils import gen_id
from backend.app.crypto.service import encrypt_field

CASE_ID = f"case_{gen_id()}"
TRACE_ID = f"trc_{gen_id()}"

# 1) 准备案件数据
db = get_session_sync()
try:
    client = Client(name_encrypted=encrypt_field("张三"), level="secret")
    db.add(client)
    db.flush()
    case = Case(
        id=CASE_ID, client_id=client.id, case_no=f"ZJL-E2E-{gen_id()[:8]}",
        title="拖欠工资及二倍工资差额案", status="intake", risk_level="medium",
        force_manual=False, level="secret",
    )
    db.add(case)
    db.commit()
    print(f"案件已创建: {CASE_ID}")
finally:
    db.close()

# 2) 运行生产主图（真实 LLM）
from orchestrator.graph import get_compiled_graph, CaseGraphState

CLIENT_INPUT = {
    "description": (
        "我于2024年1月入职某科技公司，担任软件工程师，口头约定月薪10000元。"
        "入职后公司一直未与我签订书面劳动合同。"
        "2024年4月起公司开始拖欠工资，至今拖欠3月、4月两个月工资共20000元。"
        "我多次催告，公司以经营困难为由拒绝支付。"
        "我的诉求：1）支付拖欠工资20000元；2）支付未签订书面劳动合同的二倍工资差额；"
        "3）如公司拒绝，申请劳动仲裁。"
    )
}

state: CaseGraphState = {
    "case_id": CASE_ID,
    "trace_id": TRACE_ID,
    "client_input": CLIENT_INPUT,
    "doc_type": "indictment",
    "agents_done": [],
    "redteam_rounds": 0,
}

compiled = get_compiled_graph()
config = {"configurable": {"thread_id": f"case-{CASE_ID}"}}

t0 = time.time()
final = compiled.invoke(state, config=config)
elapsed = time.time() - t0

print(f"\n=== 管道执行完成（{elapsed:.0f}s）===")
print("agents_done:", final.get("agents_done"))
print("degraded:", final.get("degraded_to_human"), "| reason:", str(final.get("degrade_reason"))[:100])
print("errors:", final.get("errors"))

tri = final.get("triage_result") or {}
print(f"\n[Triage] 类型={tri.get('category')} 风险={tri.get('risk_level')} 强制人工={tri.get('force_manual')}")
fac = final.get("fact_result") or {}
print(f"[Fact] 事实 {fac.get('fact_count')} 条, 矛盾 {len(fac.get('contradictions') or [])} 处, 剔除无出处 {len(fac.get('ungrounded_facts_removed') or [])} 条")
ont = final.get("ontology_result") or {}
print(f"[Ontology] 已映射 {len(ont.get('mapped') or {})}, 未映射 {len(ont.get('unmapped') or [])}")
res = final.get("research_result") or {}
print(f"[Research] 引用 {len(res.get('citations') or [])} 条, 引用违规 {len(res.get('citation_violations') or [])} 条")
print(f"[Research] 报告前200字: {(res.get('report') or '')[:200]}")
risk = final.get("risk_result") or {}
print(f"[Risk] 风险 {len(risk.get('risks') or [])} 条, 最高 {risk.get('top_severity')}")
draft = final.get("draft_result") or {}
print(f"[Draft] 模板 {draft.get('template_code')}, 盖章 {draft.get('disclaimer')}, 长度 {len(draft.get('content') or '')}")
rt = final.get("redteam_result") or {}
print(f"[RedTeam] 攻击 {len(rt.get('attacks') or [])} 轮次 {rt.get('round')}")
gate = final.get("gate_result") or {}
print(f"[QAGate] 通过={gate.get('passed')} 失败项={gate.get('failed_gates')}")
for c in (gate.get("checks") or []):
    if not c.get("passed"):
        print(f"  ✗ {c['gate']} {c['name']}: {c['detail'][:120]}")
gov = final.get("governance_result") or {}
print(f"[Governance] 拦截 {len(gov.get('blocks') or [])} 处")
print(f"\n[L] awaiting_review={(final.get('lawyer_result') or {}).get('awaiting_review')}")

# 3) 律师终审：批准并恢复（interrupt 暂停时审批包在 __interrupt__ payload 中）
interrupted = "__interrupt__" in final or (final.get("lawyer_result") or {}).get("awaiting_review")
if interrupted:
    print("\n=== 律师终审：批准（从 checkpoint 恢复） ===")
    from langgraph.types import Command

    decision = {"action": "approved", "comments": "事实清楚，证据链完整，同意交付", "reviewer_id": "usr_e2e_lawyer"}
    final2 = compiled.invoke(Command(resume=decision), config=config)
    print("delivery:", bool((final2.get("delivery_result") or {}).get("delivery_id")))
    print("caseops:", (final2.get("caseops_result") or {}).get("case_status"))
    print("finance bill:", (final2.get("finance_result") or {}).get("bill_amount"))
    print("learning stored:", (final2.get("learning_result") or {}).get("stored"))
    print("agents_done final:", final2.get("agents_done"))
