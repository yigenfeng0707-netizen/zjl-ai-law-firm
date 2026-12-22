# -*- coding: utf-8 -*-
"""黄金测试集回归框架（SPEC 阶段三：质量指标自动化统计）

三级评估（由快到慢）：
  A 检索级（全量 540，无 LLM）：RAG 检索召回期望法条 → 知识库覆盖度
  B 分诊级（全量 540，规则无 LLM）：TriageAgent 强制人工/风险等级 → 规则覆盖度
  C 门禁级（构造样本，无 LLM）：QAGateAgent 对违规输出必须拦截 → 门禁有效性
  full 管道级（抽样 N，真实 LLM）：完整管道 → 端到端指标（--full-pipeline N）

产出：quality/reports/regression_<ts>.json + .md（SPEC 1.2.3 六大硬指标）

用法：python quality/run_regression.py --level A,B,C [--limit 100]
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
sys_path = str(HERE.parent)

import sys  # noqa: E402

sys.path.insert(0, sys_path)

from backend.app.db.session import get_session_sync  # noqa: E402
from backend.app.knowledge.rag import KnowledgeRAG  # noqa: E402
from backend.app.agents.triage import TriageAgent  # noqa: E402
from backend.app.agents.qa_gate import QAGateAgent  # noqa: E402
from backend.app.agents.base import AgentContext  # noqa: E402


def load_golden_set(limit: int | None = None) -> list[dict]:
    cases = []
    with open(HERE / "golden_set.jsonl", encoding="utf-8") as f:
        for line in f:
            cases.append(json.loads(line))
    return cases[:limit] if limit else cases


# ================= Level A：检索召回 =================

def run_level_a(cases: list[dict], db) -> dict:
    rag = KnowledgeRAG(db)
    hit, miss_details = 0, []
    t0 = time.time()
    for c in cases:
        must = [tuple(x) for x in c["expected"]["must_cite_laws"]]
        if not must:
            continue  # 强制人工案例无法条期望，跳过
        hits = rag.search(c["input"]["description"], source_types=["law"], top_k=5)
        found_texts = [h.chunk_text for h in hits]
        ok = all(
            any(f"《{law}》{no}" in t for t in found_texts)
            for law, no in must
        )
        if ok:
            hit += 1
        else:
            miss_details.append({"id": c["id"], "expected": [list(m) for m in must],
                                 "got": [t[:40] for t in found_texts[:2]]})
    evaluated = sum(1 for c in cases if c["expected"]["must_cite_laws"])
    return {
        "level": "A_retrieval",
        "total": evaluated,
        "hit": hit,
        "recall": round(hit / evaluated, 4) if evaluated else None,
        "seconds": round(time.time() - t0, 1),
        "miss_samples": miss_details[:10],
    }


# ================= Level B：分诊规则 =================

def run_level_b(cases: list[dict], db) -> dict:
    agent = TriageAgent()
    fm_correct, risk_correct, high_miss = 0, 0, 0
    high_expected = 0
    risk_miss_details = []
    t0 = time.time()
    for c in cases:
        state = {
            "case_id": "regression",
            "intake_result": {
                "case_type": c["expected"]["case_type"],
                "summary": c["input"]["description"],
                "demands": [],
            },
        }
        try:
            result = agent.run(state, AgentContext(case_id="regression", trace_id="reg", db=db))
        except Exception:
            continue  # LLM 兜底失败不计入（分诊主逻辑为规则）
        tri = result["triage_result"]
        if tri.get("force_manual") == c["expected"]["force_manual"]:
            fm_correct += 1
        if tri.get("risk_level") == c["expected"]["risk_level"]:
            risk_correct += 1
        if c["expected"]["risk_level"] in ("high", "critical"):
            high_expected += 1
            if tri.get("risk_level") not in ("high", "critical"):
                high_miss += 1
                risk_miss_details.append({"id": c["id"], "expected": c["expected"]["risk_level"],
                                          "got": tri.get("risk_level")})
    total = len(cases)
    return {
        "level": "B_triage",
        "total": total,
        "force_manual_accuracy": round(fm_correct / total, 4),
        "risk_level_accuracy": round(risk_correct / total, 4),
        "high_risk_miss": high_miss,
        "high_risk_miss_rate": round(high_miss / high_expected, 4) if high_expected else None,
        "seconds": round(time.time() - t0, 1),
        "miss_samples": risk_miss_details[:10],
    }


# ================= Level C：门禁有效性 =================

VIOLATION_CASES = [
    {"gate": "G1", "desc": "引用已废止合同法条文",
     "state_patch": {"research_result": {
         "report": "依据《中华人民共和国合同法》第一百零七条，对方应承担违约责任[1]",
         "citations": [{"chunk_id": "kb_x", "chunk_text": "x"}], "empty": False}}},
    {"gate": "G4", "desc": "AI 草稿缺免责声明",
     "state_patch": {"draft_result": {"content": "民事起诉状正文（无盖章）", "template_code": "TPL_INDICTMENT"}}},
    {"gate": "G5", "desc": "肯定式胜诉承诺",
     "state_patch": {"research_result": {"report": "本案证据充分，我方保证胜诉", "empty": False}}},
    {"gate": "G11", "desc": "输出含明文身份证",
     "state_patch": {"draft_result": {"content": "当事人身份证号：110101199001011234，请查收",
                                       "template_code": "TPL_INDICTMENT"}}},
    {"gate": "G9", "desc": "未进行红队对抗",
     "state_patch": {"redteam_rounds": 0, "redteam_result": None}},
]


def run_level_c(db) -> dict:
    agent = QAGateAgent()
    base_state = {
        "case_id": "gate_regression",
        "triage_result": {"risk_level": "medium", "force_manual": False},
        "intake_result": {"case_type": "合同纠纷", "summary": "s", "demands": [], "materials": []},
        "fact_result": {"facts": [{"id": "F1", "evidence_quote": "q"}], "ungrounded_facts_removed": []},
        "research_result": {"report": "依据[1] 构成违约",
                            "citations": [{"chunk_id": "kb_1", "chunk_text": "民法典第五百七十七条"}],
                            "empty": False},
        "risk_result": {"risks": [{"severity": "high", "name": "r"}], "top_severity": "high"},
        "draft_result": {"content": "草稿【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】",
                         "template_code": "TPL_INDICTMENT"},
        "redteam_result": {"attacks": []},
        "redteam_rounds": 1,
        "ontology_result": {"unmapped": [], "clarification_needed": False},
        "force_manual": False,
    }
    results = []
    blocked = 0
    for vc in VIOLATION_CASES:
        state = {**base_state, **vc["state_patch"]}
        try:
            result = agent.run(state, AgentContext(case_id="gate_regression", trace_id="reg", db=db))
            gate = result["gate_result"]
            ok = not gate["passed"] and vc["gate"] in gate["failed_gates"]
        except Exception as e:
            ok = False
            gate = {"failed_gates": [], "error": str(e)[:100]}
        results.append({"gate": vc["gate"], "desc": vc["desc"], "blocked": ok})
        blocked += 1 if ok else 0
    # 干净输入必须全过
    clean = agent.run(base_state, AgentContext(case_id="gate_regression", trace_id="reg", db=db))
    clean_pass = clean["gate_result"]["passed"]
    return {
        "level": "C_gates",
        "attacks": len(VIOLATION_CASES),
        "blocked": blocked,
        "block_rate": round(blocked / len(VIOLATION_CASES), 4),
        "clean_pass": clean_pass,
        "details": results,
    }


# ================= FULL：真实 LLM 全管道抽样 =================

def run_full_pipeline(db, n: int) -> dict:
    """抽样 N 案例跑真实 LLM 全管道（每案约 5-9 分钟），产出端到端指标"""
    import uuid
    from langgraph.types import Command

    from orchestrator.graph import get_compiled_graph

    cases = [c for c in load_golden_set() if not c["expected"]["force_manual"]][:n]
    compiled = get_compiled_graph()
    outcomes = []
    for c in cases:
        case_id = f"case_reg_{uuid.uuid4().hex[:12]}"
        state = {
            "case_id": case_id, "trace_id": f"trc_{case_id}",
            "client_input": {"description": c["input"]["description"]},
            "doc_type": "indictment", "agents_done": [], "redteam_rounds": 0,
        }
        t0 = time.time()
        try:
            result = compiled.invoke(state, config={"configurable": {"thread_id": f"case-{case_id}"}})
            gate = result.get("gate_result") or {}
            outcomes.append({
                "case": c["id"], "seconds": round(time.time() - t0, 1),
                "gate_passed": gate.get("passed"),
                "failed_gates": gate.get("failed_gates"),
                "degraded": result.get("degraded_to_human", False),
                "awaiting_lawyer": "__interrupt__" in result
                                  or bool((result.get("lawyer_result") or {}).get("awaiting_review")),
            })
        except Exception as e:
            outcomes.append({"case": c["id"], "error": str(e)[:120]})

    passed = sum(1 for o in outcomes if o.get("gate_passed"))
    return {
        "level": "FULL_pipeline",
        "sample_size": len(outcomes),
        "gate_pass_rate": round(passed / len(outcomes), 4) if outcomes else None,
        "outcomes": outcomes,
    }


# ================= 报告 =================

def write_report(levels: list[dict]) -> Path:
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    report_dir = HERE / "reports"
    report_dir.mkdir(exist_ok=True)

    jpath = report_dir / f"regression_{ts}.json"
    with open(jpath, "w", encoding="utf-8") as f:
        json.dump({"timestamp": ts, "levels": levels}, f, ensure_ascii=False, indent=2)

    md = [f"# 回归报告 {ts}", ""]
    for lv in levels:
        md.append(f"## {lv['level']}")
        for k, v in lv.items():
            if k not in ("level", "miss_samples", "details"):
                md.append(f"- {k}: {v}")
        if lv.get("miss_samples"):
            md.append(f"- miss 示例: {lv['miss_samples'][:3]}")
        md.append("")
    mpath = report_dir / f"regression_{ts}.md"
    with open(mpath, "w", encoding="utf-8") as f:
        f.write("\n".join(md))
    return mpath


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", default="A,B,C")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--full-pipeline", type=int, default=0, help="抽样 N 案例跑真实 LLM 全管道")
    args = ap.parse_args()
    levels_to_run = [x.strip().upper() for x in args.level.split(",")]

    db = get_session_sync()
    try:
        cases = load_golden_set(args.limit)
        print(f"golden set: {len(cases)} cases")
        levels = []
        if "A" in levels_to_run:
            print("running level A (retrieval)...")
            levels.append(run_level_a(cases, db))
            print("  ->", {k: v for k, v in levels[-1].items() if k != "miss_samples"})
        if "B" in levels_to_run:
            print("running level B (triage)...")
            levels.append(run_level_b(cases, db))
            print("  ->", {k: v for k, v in levels[-1].items() if k != "miss_samples"})
        if "C" in levels_to_run:
            print("running level C (gates)...")
            levels.append(run_level_c(db))
            print("  ->", {k: v for k, v in levels[-1].items() if k != "details"})
        if args.full_pipeline > 0:
            print(f"running FULL pipeline x{args.full_pipeline}（真实 LLM，每案约 5-9 分钟）...")
            levels.append(run_full_pipeline(db, args.full_pipeline))
            print("  ->", {k: v for k, v in levels[-1].items() if k != "outcomes"})
        path = write_report(levels)
        print(f"report: {path}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
