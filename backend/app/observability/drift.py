"""线上质量漂移监测（QA-01）：门禁失败率、降级率、人工驳回率、LLM 解析失败率、兜底率、单案成本与周报表归档"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import AgentRun, AuditLog, LlmUsageRecord
from backend.app.observability.cost import create_alert_event


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def compute_drift_report(db: Session, *, days: int = 1, settings=None) -> dict[str, Any]:
    from backend.app.core.config import get_settings

    s = settings or get_settings()
    days = max(1, min(int(days), 90))
    since = datetime.utcnow() - timedelta(days=days)

    agent_runs = db.execute(
        select(AgentRun.status, AgentRun.agent_name, AgentRun.result_json).where(AgentRun.started_at >= since)
    ).all()
    total_runs = len(agent_runs)
    failed_or_degraded = sum(1 for st, _, _ in agent_runs if st in ("failed", "degraded"))

    gate_total = gate_failed = 0
    for st, name, rj in agent_runs:
        if name != "QAGateAgent" or st != "success" or not rj:
            continue
        try:
            payload = json.loads(rj)
        except (ValueError, TypeError):
            continue
        passed = payload.get("gate_passed")
        if passed is None:
            passed = (payload.get("gate_result") or {}).get("passed")
        if passed is None:
            continue
        gate_total += 1
        if not passed:
            gate_failed += 1

    usage_rows = db.execute(
        select(
            LlmUsageRecord.fallback, LlmUsageRecord.json_parse_error, LlmUsageRecord.cost_cny, LlmUsageRecord.case_id
        ).where(LlmUsageRecord.created_at >= since)
    ).all()
    llm_calls = len(usage_rows)
    fallback_calls = sum(1 for fb, _, _, _ in usage_rows if fb)
    parse_errors = sum(1 for _, pe, _, _ in usage_rows if pe)
    llm_cost = sum(float(c or 0) for _, _, c, _ in usage_rows)
    distinct_cases = len({cid for _, _, _, cid in usage_rows if cid})

    review_rows = (
        db.execute(
            select(AuditLog.action).where(
                AuditLog.action.in_(["LAWYER_APPROVED", "LAWYER_REJECTED"]),
                AuditLog.created_at >= since,
            )
        )
        .scalars()
        .all()
    )
    approved = sum(1 for a in review_rows if a == "LAWYER_APPROVED")
    rejected = sum(1 for a in review_rows if a == "LAWYER_REJECTED")
    review_total = approved + rejected

    metrics = {
        "gate_fail_rate": _rate(gate_failed, gate_total),
        "degraded_rate": _rate(failed_or_degraded, total_runs),
        "fallback_rate": _rate(fallback_calls, llm_calls),
        "llm_parse_error_rate": _rate(parse_errors, llm_calls),
        "human_reject_rate": _rate(rejected, review_total),
        "avg_case_cost_cny": round(llm_cost / distinct_cases, 6) if distinct_cases else None,
    }
    samples = {
        "agent_runs": total_runs,
        "gate_runs": gate_total,
        "llm_calls": llm_calls,
        "review_decisions": review_total,
        "distinct_cases": distinct_cases,
    }
    thresholds = {
        "gate_fail_rate": float(s.drift_gate_fail_rate_max),
        "fallback_rate": float(s.drift_fallback_rate_max),
        "human_reject_rate": float(s.drift_human_reject_rate_max),
        "llm_parse_error_rate": float(s.drift_llm_parse_error_rate_max),
    }
    denominators = {
        "gate_fail_rate": gate_total,
        "fallback_rate": llm_calls,
        "human_reject_rate": review_total,
        "llm_parse_error_rate": llm_calls,
    }
    min_samples = int(s.drift_min_samples or 1)
    breaches: list[dict[str, Any]] = []
    for metric_key, limit in thresholds.items():
        val = metrics[metric_key]
        denom = denominators[metric_key]
        if val is not None and denom >= min_samples and val > limit:
            breaches.append(
                {
                    "metric": metric_key,
                    "value": val,
                    "threshold": limit,
                    "samples": denom,
                    "message": f"线上漂移告警：{metric_key} = {val:.2%} 超过阈值 {limit:.2%}（样本 {denom}）",
                }
            )
    return {
        "window_days": days,
        "since": since.isoformat(),
        "generated_at": datetime.utcnow().isoformat(),
        "metrics": metrics,
        "samples": samples,
        "thresholds": thresholds,
        "min_samples": min_samples,
        "breaches": breaches,
    }


def run_drift_check(
    db: Session,
    *,
    days: int = 1,
    archive: bool = False,
    dedup_suffix: str | None = None,
    settings=None,
) -> dict[str, Any]:
    """执行漂移检查：超阈生成告警与通知；archive=True 时归档 JSON+Markdown 报告到 quality/reports/"""
    report = compute_drift_report(db, days=days, settings=settings)
    day_key = datetime.utcnow().strftime("%Y%m%d")
    suffix = f":{dedup_suffix}" if dedup_suffix else ""
    alerts_created = 0
    for b in report["breaches"]:
        _, created = create_alert_event(
            db,
            kind=f"drift_{b['metric']}",
            metric_value=float(b["value"]),
            threshold=float(b["threshold"]),
            message=b["message"],
            dedup_key=f"drift_{b['metric']}:{day_key}{suffix}",
            notify_role_codes=["super_admin", "admin", "qa", "managing_partner"],
        )
        if created:
            alerts_created += 1
    report["alerts_created"] = alerts_created
    report["archived_files"] = []
    if archive:
        out_dir = Path("quality/reports")
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        json_path = out_dir / f"drift_report_{stamp}.json"
        md_path = out_dir / f"drift_report_{stamp}.md"
        json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        m = report["metrics"]
        md = [
            f"# 线上质量漂移报告（窗口 {days} 天）",
            "",
            f"- 生成时间：{report['generated_at']}",
            f"- 样本量：{report['samples']}",
            f"- 门禁失败率：{m['gate_fail_rate']}（阈值 {report['thresholds']['gate_fail_rate']}）",
            f"- 降级/失败率：{m['degraded_rate']}",
            f"- 兜底触发率：{m['fallback_rate']}（阈值 {report['thresholds']['fallback_rate']}）",
            f"- LLM 解析失败率：{m['llm_parse_error_rate']}（阈值 {report['thresholds']['llm_parse_error_rate']}）",
            f"- 人工驳回率：{m['human_reject_rate']}（阈值 {report['thresholds']['human_reject_rate']}）",
            f"- 平均单案 LLM 成本：{m['avg_case_cost_cny']} 元",
            f"- 超阈项：{len(report['breaches'])} 项，新建告警 {alerts_created} 条",
        ]
        md_path.write_text("\n".join(md) + "\n", encoding="utf-8")
        report["archived_files"] = [str(json_path.as_posix()), str(md_path.as_posix())]
    return report
