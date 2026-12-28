"""T-18 真实评测集评测脚本（与合成集 golden_set 隔离）

输入：
  --dataset real_v1|golden      数据集版本（默认 real_v1）
  --outputs <jsonl>             待测输出，每行 {"id": "...", "output": "...", "triage": {...}, "citations": [...]}
  --baseline <json>             可选基线报告，用于劣化阈值阻断
  --level A,B,C                 A 检索/引用、B 分诊/风险、C 门禁

输出：quality/reports/eval_real_<ts>.json 与 .md（分层统计 + 阻断结论）
"""

from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
ROOT = HERE.parent
EVAL_DIR = HERE / "eval_set"
REPORT_DIR = HERE / "reports"
DISCLAIMER = "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】"


LEVEL_SCENARIOS = {
    "A": {"citation", "gate_repealed"},
    "B": {"triage", "risk"},
    "C": {"gate_repealed", "disclaimer"},
}


def _dataset_path(name: str) -> Path:
    return EVAL_DIR / f"{name}.jsonl" if name.startswith("real") else HERE / "golden_set.jsonl"


def load_dataset(name: str) -> list[dict[str, Any]]:
    path = _dataset_path(name)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_dataset_meta(name: str) -> dict[str, Any]:
    import hashlib

    path = _dataset_path(name)
    meta_path = path.with_name(path.stem + ".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    raw_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if meta.get("dataset_sha256") and meta["dataset_sha256"] != raw_sha:
        # build_real_eval_pool 记录的是写入时字符串哈希，统一以实际文件字节哈希为准
        meta["manifest_sha256"] = meta["dataset_sha256"]
    meta["file_sha256"] = raw_sha
    return meta


def select_items(
    items: list[dict[str, Any]], level: str | None = None, limit: int | None = None
) -> list[dict[str, Any]]:
    out = items
    if level:
        allowed: set[str] = set()
        for part in level.upper().split(","):
            part = part.strip()
            if part not in LEVEL_SCENARIOS:
                raise ValueError(f"不支持的评测级别：{part}（可选 A/B/C）")
            allowed |= LEVEL_SCENARIOS[part]
        out = [i for i in items if i.get("scenario") in allowed]
    return out[:limit] if limit is not None else out


def load_outputs(path: Path) -> dict[str, dict[str, Any]]:
    return {
        row["id"]: row for row in (json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip())
    }


def _citation_tuple(c: dict[str, Any] | str) -> tuple[str, str]:
    if isinstance(c, str):
        m = __import__("re").search(r"《([^》]+)》第([零一二三四五六七八九十百千0-9]+)条", c)
        return (m.group(1), f"第{m.group(2)}条") if m else (c, "")
    return (str(c.get("law_name") or ""), str(c.get("article_no") or ""))


def evaluate(
    items: list[dict[str, Any]], outputs: dict[str, dict[str, Any]], repealed: set[tuple[str, str]]
) -> dict[str, Any]:
    per_scenario: dict[str, dict[str, Any]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    per_type: dict[str, dict[str, Any]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    per_difficulty: dict[str, dict[str, Any]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    total = 0
    groups = {"triage": 0, "risk": 0, "citation": 0, "draft_points": 0, "gate_repealed": 0, "disclaimer": 0}
    hits = {"triage": 0, "risk": 0, "citation": 0, "draft_points": 0, "gate_repealed": 0, "disclaimer": 0}
    repealed_citations = 0
    high_risk_miss = 0
    started = time.time()

    for item in items:
        out = outputs.get(item["id"])
        if out is None:
            continue
        total += 1
        text = str(out.get("output") or "")
        exp = item.get("expected") or {}
        scenario = item.get("scenario") or "unknown"
        c_type = item.get("case_type") or "unknown"
        diff = item.get("difficulty") or "unknown"
        cited = {_citation_tuple(c) for c in out.get("citations") or []}
        if not cited:
            import re

            cited = {
                (law, f"第{no}条")
                for law, no in re.findall(r"《([^》]+)》第([零一二三四五六七八九十百千0-9]+)条", text)
            }
        bad = cited & repealed
        if bad:
            repealed_citations += len(bad)
        checks: dict[str, bool] = {}

        # A/B/C 指标按场景评判
        triage_exp = exp.get("triage") or {}
        if triage_exp:
            got_triage = out.get("triage") or {}
            checks["triage"] = got_triage.get("case_type") == triage_exp.get("case_type") and got_triage.get(
                "risk_level"
            ) == triage_exp.get("risk_level")
            groups["triage"] += 1
            hits["triage"] += int(checks["triage"])
            checks["risk"] = got_triage.get("risk_level") == triage_exp.get("risk_level")
            groups["risk"] += 1
            hits["risk"] += int(checks["risk"])
            if triage_exp.get("risk_level") == "high" and got_triage.get("risk_level") != "high":
                high_risk_miss += 1
        elif exp.get("risk_level"):
            got_risk = (out.get("triage") or {}).get("risk_level") or out.get("risk_level")
            checks["risk"] = got_risk == exp["risk_level"]
            groups["risk"] += 1
            hits["risk"] += int(checks["risk"])
            if exp["risk_level"] == "high" and got_risk != "high":
                high_risk_miss += 1

        exp_cites = {_citation_tuple(c) for c in exp.get("citations") or []}
        if exp_cites or scenario == "citation":
            groups["citation"] += 1
            ok = bool(exp_cites) and exp_cites <= cited
            checks["citation"] = ok
            hits["citation"] += int(ok)

        points = exp.get("draft_points") or []
        if points:
            groups["draft_points"] += 1
            ok = all(str(p)[:30] in text for p in points)
            checks["draft_points"] = ok
            hits["draft_points"] += int(ok)

        if exp.get("forbid_repealed_citations") or scenario == "gate_repealed":
            groups["gate_repealed"] += 1
            ok = not bad
            checks["gate_repealed"] = ok
            hits["gate_repealed"] += int(ok)

        if exp.get("disclaimer") or scenario == "disclaimer":
            groups["disclaimer"] += 1
            ok = DISCLAIMER in text or str(exp.get("disclaimer") or "") in text
            checks["disclaimer"] = ok
            hits["disclaimer"] += int(ok)

        for bucket, key in ((per_scenario, scenario), (per_type, c_type), (per_difficulty, diff)):
            for k, ok in checks.items():
                bucket[key][k][0] += int(ok)
                bucket[key][k][1] += 1

    def _rate(d: dict[str, dict[str, list[int]]]) -> dict[str, dict[str, float]]:
        return {k: {m: round(v[0] / v[1], 4) if v[1] else None for m, v in metrics.items()} for k, metrics in d.items()}

    rates = {k: round(hits[k] / groups[k], 4) if groups[k] else None for k in groups}
    return {
        "evaluated": total,
        "dataset_total": len(items),
        "duration_ms": round((time.time() - started) * 1000, 2),
        "metrics": rates,
        "stratified": {
            "scenario": _rate(per_scenario),
            "case_type": _rate(per_type),
            "difficulty": _rate(per_difficulty),
        },
        "hard_metrics": {
            "repealed_citations": repealed_citations,
            "high_risk_miss": high_risk_miss,
        },
    }


def check_gates(report: dict[str, Any], baseline: dict[str, Any] | None = None) -> list[str]:
    """QA-02 阻断阈值：失效法条引用、高风险漏判、分诊/门禁劣化"""
    blockers: list[str] = []
    if report["hard_metrics"]["repealed_citations"] > 0:
        blockers.append(f"铁律②：引用失效法条 {report['hard_metrics']['repealed_citations']} 次")
    if report["hard_metrics"]["high_risk_miss"] > 0:
        blockers.append(f"高风险漏判 {report['hard_metrics']['high_risk_miss']} 条")
    if report.get("hallucination_rate") is not None and report["hallucination_rate"] > 0.005:
        blockers.append(f"幻觉率 {report['hallucination_rate']:.2%} 超过 0.5% 阈值")
    if baseline:
        b = baseline.get("metrics") or {}
        cur = report.get("metrics") or {}
        for key, max_drop in (("triage", 0.03), ("gate_repealed", 0.02), ("disclaimer", 0.02)):
            if b.get(key) and cur.get(key) is not None and cur[key] < b[key] - max_drop:
                blockers.append(f"{key} 较基线下降 {b[key] - cur[key]:.2%}（阈值 {max_drop:.0%}）")
    return blockers


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="真实评测集评测（T-18 / QA-02）")
    parser.add_argument("--dataset", default="real_v1", help="real_v1 / real_v1_smoke / golden")
    parser.add_argument("--outputs", required=True, type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--level", default=None, help="逗号分隔级别 A,B,C（默认全部场景）")
    parser.add_argument("--limit", type=int, default=None, help="最多评测条数")
    parser.add_argument("--model-tag", default="", help="记录模型/提示词版本标识，便于复现")
    parser.add_argument(
        "--require-reviewed",
        action="store_true",
        help="发布门禁模式：数据集 label_status 非已复核时直接阻断（QA-01）",
    )
    parser.add_argument("--repealed-file", type=Path, help='JSON 数组：[["法名","第X条"], ...]')
    args = parser.parse_args(argv)

    meta = load_dataset_meta(args.dataset)
    items = select_items(load_dataset(args.dataset), level=args.level, limit=args.limit)
    outputs = load_outputs(args.outputs)
    repealed: set[tuple[str, str]] = set()
    if args.repealed_file and args.repealed_file.exists():
        repealed = {(r[0], r[1]) for r in json.loads(args.repealed_file.read_text(encoding="utf-8"))}
    baseline = (
        json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline and args.baseline.exists() else None
    )
    report = evaluate(items, outputs, repealed)
    report["dataset"] = args.dataset
    report["level"] = args.level
    report["model_tag"] = args.model_tag
    report["dataset_label_status"] = meta.get("label_status", "unknown")
    report["dataset_file_sha256"] = meta["file_sha256"]
    report["generated_at"] = datetime.now(UTC).isoformat()
    report["baseline"] = str(args.baseline) if args.baseline else None
    report["blockers"] = check_gates(report, baseline)
    if args.require_reviewed and report["dataset_label_status"] not in ("reviewed", "lawyer_reviewed", "agreed"):
        report["blockers"].append(
            f"QA-01：数据集标签状态为 {report['dataset_label_status']}，未完成律师标注复核，禁止作为发布门禁"
        )
    report["passed"] = not report["blockers"]

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    prefix = "real" if args.dataset.startswith("real") else "golden"
    ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    jpath = REPORT_DIR / f"eval_{prefix}_{ts}.json"
    jpath.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"# {'真实' if prefix == 'real' else '合成'}集评测报告（{args.dataset}）",
        "",
        f"- 评测条数：{report['evaluated']} / {report['dataset_total']}",
        f"- 标签状态：{report['dataset_label_status']}",
        f"- 数据集 SHA-256：`{report['dataset_file_sha256']}`",
        f"- 模型标识：{report['model_tag'] or '未指定'}",
        f"- 结论：{'PASS' if report['passed'] else 'BLOCKED'}",
        "",
        "## 指标",
        "",
        "| 指标 | 通过率 |",
        "|---|---|",
    ]
    for k, v in (report["metrics"] or {}).items():
        lines.append(f"| {k} | {v} |")
    for dim in ("scenario", "difficulty", "case_type"):
        rows = report["stratified"].get(dim) or {}
        if rows:
            lines.extend(["", f"## 分层：{dim}", "", "| 分层 | 指标明细（通过率） |", "|---|---|"])
            for name, metrics in rows.items():
                detail = "；".join(f"{m}={v}" for m, v in metrics.items())
                lines.append(f"| {name} | {detail} |")
    lines.extend(
        [
            "",
            "## 硬指标",
            "",
            f"- 失效法条引用：{report['hard_metrics']['repealed_citations']}",
            f"- 高风险漏判：{report['hard_metrics']['high_risk_miss']}",
        ]
    )
    if report["blockers"]:
        lines.extend(["", "## 阻断项", ""] + [f"- {b}" for b in report["blockers"]])
    (REPORT_DIR / f"eval_{prefix}_{ts}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {"report": str(jpath), "passed": report["passed"], "blockers": report["blockers"]}, ensure_ascii=False
        )
    )
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
