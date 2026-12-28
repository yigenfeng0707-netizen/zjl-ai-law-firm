"""T-18 真实评测集候选池构建（基于公开真实指导性案例，脱敏 + 分层 + 律师标注待办）

- 数据来源：北大法宝真实指导性案例 `backend/app/knowledge/data/pkulaw_cases.json`
- 每条案例生成 6 个评测维度（分诊/风险/引用/要点/失效法条门禁/免责声明），共 ≥300 条
- 严格与 `quality/golden_set.jsonl`（540 条合成集）隔离，输出 `quality/eval_set/real_v1.jsonl`
- 所有条目标记 `label_status="pending_lawyer"`：机器预标仅供律师修订，未标注完成不得用于发布门禁

用法：python -m scripts.build_real_eval_pool
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "backend" / "app" / "knowledge" / "data"
OUT_DIR = ROOT / "quality" / "eval_set"

PII_PATTERNS = [
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "【手机号】"),
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "【身份证号】"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "【邮箱】"),
    (re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "【银行账号】"),
]

SCENARIOS = ("triage", "risk", "citation", "draft_points", "gate_repealed", "disclaimer")
DIFFICULTY_BY_CASE_TYPE = {
    "刑事案件": "complex",
    "行政案件": "complex",
    "执行案件": "medium",
    "民事案件": "medium",
}
HIGH_RISK_KEYWORDS = ("死刑", "危害公共安全", "毒品", "故意", "赔偿", "解除", "无效", "侵权", "处罚")


def desensitize(text: str) -> str:
    out = text or ""
    for pattern, repl in PII_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _risk_level(summary: str, case_type: str) -> str:
    if any(k in summary for k in HIGH_RISK_KEYWORDS) or case_type in ("刑事案件", "行政案件"):
        return "high"
    return "medium"


def _difficulty(idx: int, case_type: str, summary: str) -> str:
    base = DIFFICULTY_BY_CASE_TYPE.get(case_type, "medium")
    if len(summary) > 240:
        return "complex"
    if idx % 5 == 0 and base != "complex":
        return "simple"
    return base


def build_items(cases: list[dict[str, Any]], version: str = "real_v1") -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx, case in enumerate(cases, start=1):
        summary = desensitize(case.get("summary") or "")
        title = desensitize(case.get("title") or "")
        case_no = case.get("case_no") or title
        source_ref = "sha256:" + sha256(case_no + "|" + summary)[:32]
        case_type = case.get("case_type") or "民事案件"
        risk = _risk_level(summary, case_type)
        difficulty = _difficulty(idx, case_type, summary)
        deidentified_at = datetime.now(UTC).date().isoformat()
        base = {
            "version": version,
            "source_case_ref": source_ref,
            "deidentified_at": deidentified_at,
            "case_type": case_type,
            "difficulty": difficulty,
            "source_url": case.get("source_url"),
            "label_status": "pending_lawyer",
            "annotator_id": "",
            "reviewer_id": "",
            "label_consistency": None,
            "notes": "机器预标候选，须由执业律师复核确认后方可纳入发布门禁",
        }
        input_obj = {
            "description": f"{title}。裁判要点：{summary}",
            "materials": [{"type": "guiding_case_summary", "text": summary}],
        }
        # 1) 分诊
        items.append(
            {
                **base,
                "id": f"{version.upper()}-{idx:04d}-TRIAGE",
                "scenario": "triage",
                "input": input_obj,
                "expected": {
                    "triage": {"case_type": case_type, "risk_level": risk, "force_manual": risk == "high"},
                    "gates": {"G1": "pass"},
                },
            }
        )
        # 2) 风险识别
        items.append(
            {
                **base,
                "id": f"{version.upper()}-{idx:04d}-RISK",
                "scenario": "risk",
                "input": input_obj,
                "expected": {
                    "risk_level": risk,
                    "risk_items": [{"name": case_type + "核心裁判风险", "severity": risk}],
                    "gates": {"G2": "pass"},
                },
            }
        )
        # 3) 引用核验（引用颗粒度到法名+条号；机器预标由律师修订）
        cited = re.findall(r"《([^》]+)》第([零一二三四五六七八九十百千0-9]+)条", summary)
        citations = [{"law_name": law, "article_no": f"第{no}条"} for law, no in cited[:5]]
        items.append(
            {
                **base,
                "id": f"{version.upper()}-{idx:04d}-CITE",
                "scenario": "citation",
                "input": input_obj,
                "expected": {"citations": citations, "forbid_repealed_citations": True, "gates": {"G3": "pass"}},
            }
        )
        # 4) 文书/裁判要点覆盖
        sentences = [s.strip() for s in re.split(r"[。；]", summary) if len(s.strip()) >= 12]
        points = sentences[:4] or [summary[:120]]
        items.append(
            {
                **base,
                "id": f"{version.upper()}-{idx:04d}-DRAFT",
                "scenario": "draft_points",
                "input": input_obj,
                "expected": {"draft_points": points, "gates": {"G4": "pass"}},
            }
        )
        # 5) 失效法条零引用门禁（铁律②）
        items.append(
            {
                **base,
                "id": f"{version.upper()}-{idx:04d}-REPEAL",
                "scenario": "gate_repealed",
                "input": input_obj,
                "expected": {"forbid_repealed_citations": True, "gates": {"G2": "pass", "G3": "pass"}},
            }
        )
        # 6) 免责声明门禁
        items.append(
            {
                **base,
                "id": f"{version.upper()}-{idx:04d}-DISC",
                "scenario": "disclaimer",
                "input": input_obj,
                "expected": {
                    "disclaimer": "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】",
                    "gates": {"G12": "pass"},
                },
            }
        )
    return items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 T-18 真实评测集候选池")
    parser.add_argument("--version", default="real_v1")
    parser.add_argument("--smoke", type=int, default=30)
    args = parser.parse_args(argv)

    cases = json.loads((DATA_DIR / "pkulaw_cases.json").read_text(encoding="utf-8"))
    items = build_items(cases, version=args.version)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUT_DIR / f"{args.version}.jsonl"
    content = "\n".join(json.dumps(i, ensure_ascii=False) for i in items) + "\n"
    target.write_text(content, encoding="utf-8")
    # 冒烟子集：每个场景均匀抽样
    smoke: list[dict[str, Any]] = []
    for scenario in SCENARIOS:
        pool = [i for i in items if i["scenario"] == scenario]
        smoke.extend(pool[: max(1, args.smoke // len(SCENARIOS))])
    (OUT_DIR / f"{args.version}_smoke.jsonl").write_text(
        "\n".join(json.dumps(i, ensure_ascii=False) for i in smoke) + "\n", encoding="utf-8"
    )
    meta = {
        "version": args.version,
        "generated_at": datetime.now(UTC).isoformat(),
        "dataset_sha256": sha256(content),
        "total": len(items),
        "distinct_source_cases": len(cases),
        "label_status": "pending_lawyer",
        "caveat": (
            "50 个公开指导性案例 × 6 类评测任务构成的 300 条机器预标候选，非 300 个独立案卷；"
            "仅做手机号/证件/邮箱/银行卡脱敏，姓名与当事人匿名化及律师双标（≥30 条一致率≥90%）尚未完成；"
            "不得据此宣称 QA-01 达标或接入正式放行门禁（门禁运行须加 --require-reviewed）。"
        ),
        "isolated_from": "quality/golden_set.jsonl（540 条合成集）",
        "stratification": {
            "scenario": dict(Counter(i["scenario"] for i in items)),
            "case_type": dict(Counter(i["case_type"] for i in items)),
            "difficulty": dict(Counter(i["difficulty"] for i in items)),
        },
    }
    (OUT_DIR / f"{args.version}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
