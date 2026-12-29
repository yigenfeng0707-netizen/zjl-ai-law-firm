"""成本看板与预算护栏（OBS-02）：按租户/案件/模型统计 token 与费用、日/月预算与单案超阈告警"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.core.utils import DomainError
from backend.app.models import LlmUsageRecord, OpsAlertEvent
from backend.app.observability.context import current_agent_name, current_case_id, current_trace_id, last_usage_id

logger = structlog.get_logger(__name__)

# 元 / 千 token（与 FinanceAgent 档位计价口径一致；fallback 按中档计价）
TARIFF_PER_1K = {
    "low": Decimal("0.002"),
    "mid": Decimal("0.008"),
    "high": Decimal("0.020"),
    "private": Decimal("0"),
    "fallback": Decimal("0.008"),
}

_DAILY_COST_CACHE: tuple[float, float] = (0.0, 0.0)


def estimate_cost_cny(*, tier: str, total_tokens: int, mock: bool = False) -> Decimal:
    if mock:
        return Decimal("0")
    rate = TARIFF_PER_1K.get(tier, TARIFF_PER_1K["mid"])
    return (Decimal(max(0, total_tokens)) / Decimal(1000) * rate).quantize(Decimal("0.000001"))


def extract_usage_tokens(data: dict | None, prompt: str, content: str) -> tuple[int, int, int]:
    """返回 (prompt_tokens, completion_tokens, total_tokens)；无 usage 时按字符粗估 total"""
    usage = data.get("usage") if isinstance(data, dict) else None
    p_tok = c_tok = total = 0
    if isinstance(usage, dict):
        p_tok = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        c_tok = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        total = int(usage.get("total_tokens") or 0) or (p_tok + c_tok)
    if total <= 0:
        total = max(1, (len(prompt) + len(content)) // 2)
        p_tok = max(1, len(prompt) // 2)
        c_tok = max(0, total - p_tok)
    return p_tok, c_tok, total


def record_llm_usage(
    db: Session,
    *,
    model: str,
    tier: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    cost_cny: Decimal,
    latency_ms: int | None = None,
    fallback: bool = False,
    mock: bool = False,
    case_id: str | None = None,
    trace_id: str | None = None,
    agent_name: str | None = None,
    tenant_id: str | None = None,
) -> LlmUsageRecord:
    from backend.app.tenant.context import get_current_tenant_id

    eff_tid = tenant_id or get_current_tenant_id()
    from backend.app.tenant.context import tenant_context

    row = LlmUsageRecord(
        case_id=case_id if case_id is not None else (current_case_id.get() or None),
        trace_id=trace_id if trace_id is not None else (current_trace_id.get() or None),
        tenant_id=eff_tid,
        agent_name=agent_name if agent_name is not None else (current_agent_name.get() or None),
        model=(model or "unknown")[:64],
        tier=(tier or "mid")[:32],
        prompt_tokens=int(prompt_tokens or 0),
        completion_tokens=int(completion_tokens or 0),
        total_tokens=int(total_tokens or 0),
        cost_cny=cost_cny,
        latency_ms=int(latency_ms) if latency_ms is not None else None,
        fallback=bool(fallback),
        mock=bool(mock),
    )
    with tenant_context(eff_tid):
        db.add(row)
        db.commit()
    last_usage_id.set(row.id)
    return row


def record_usage_safe(**kwargs: Any) -> LlmUsageRecord | None:
    """独立会话落库用量；DB 未就绪/迁移未执行时不阻断 LLM 主调用"""
    from backend.app.db.session import get_session_sync

    db = get_session_sync()
    try:
        return record_llm_usage(db, **kwargs)
    except Exception as e:  # noqa: BLE001
        logger.warning("llm_usage_record_failed", error=str(e)[:200])
        return None
    finally:
        db.close()


def mark_last_usage_parse_error() -> None:
    """llm_json 首次解析失败重试时标记最近一条用量记录 json_parse_error=True"""
    uid = last_usage_id.get()
    if not uid:
        return
    from backend.app.db.session import get_session_sync

    db = get_session_sync()
    try:
        row = db.get(LlmUsageRecord, uid, execution_options={"skip_tenant_filter": True})
        if row is not None:
            row.json_parse_error = True
            db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("mark_parse_error_failed", error=str(e)[:120])
    finally:
        db.close()


def _today_start() -> datetime:
    now = datetime.utcnow()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def sum_cost_between(db: Session, start: datetime, end: datetime | None = None, case_id: str | None = None) -> float:
    conds = [LlmUsageRecord.created_at >= start]
    if end is not None:
        conds.append(LlmUsageRecord.created_at < end)
    if case_id:
        conds.append(LlmUsageRecord.case_id == case_id)
    val = db.execute(
        select(func.coalesce(func.sum(LlmUsageRecord.cost_cny), 0))
        .where(*conds)
        .execution_options(skip_tenant_filter=True)
    ).scalar()
    return float(val or 0)


def get_cost_summary(db: Session, *, days: int = 30, group_by: str = "model") -> dict[str, Any]:
    col_map = {
        "model": LlmUsageRecord.model,
        "case": LlmUsageRecord.case_id,
        "tenant": LlmUsageRecord.tenant_id,
        "tier": LlmUsageRecord.tier,
        "agent": LlmUsageRecord.agent_name,
    }
    if group_by not in col_map:
        raise DomainError("group_by 仅支持 model/case/tenant/tier/agent", code="INVALID_GROUP_BY")
    days = max(1, min(int(days), 365))
    since = datetime.utcnow() - timedelta(days=days)
    col = col_map[group_by]

    totals_row = db.execute(
        select(
            func.count(LlmUsageRecord.id),
            func.coalesce(func.sum(LlmUsageRecord.prompt_tokens), 0),
            func.coalesce(func.sum(LlmUsageRecord.completion_tokens), 0),
            func.coalesce(func.sum(LlmUsageRecord.total_tokens), 0),
            func.coalesce(func.sum(LlmUsageRecord.cost_cny), 0),
        )
        .where(LlmUsageRecord.created_at >= since)
        .execution_options(skip_tenant_filter=True)
    ).one()

    grouped = db.execute(
        select(
            col,
            func.count(LlmUsageRecord.id),
            func.coalesce(func.sum(LlmUsageRecord.total_tokens), 0),
            func.coalesce(func.sum(LlmUsageRecord.cost_cny), 0),
            func.coalesce(func.sum(LlmUsageRecord.prompt_tokens), 0),
            func.coalesce(func.sum(LlmUsageRecord.completion_tokens), 0),
        )
        .where(LlmUsageRecord.created_at >= since)
        .group_by(col)
        .order_by(func.coalesce(func.sum(LlmUsageRecord.cost_cny), 0).desc())
        .limit(200)
        .execution_options(skip_tenant_filter=True)
    ).all()

    items = [
        {
            "key": str(r[0]) if r[0] is not None else "(未关联)",
            "calls": int(r[1]),
            "total_tokens": int(r[2]),
            "cost_cny": round(float(r[3]), 6),
            "prompt_tokens": int(r[4]),
            "completion_tokens": int(r[5]),
        }
        for r in grouped
    ]
    return {
        "days": days,
        "group_by": group_by,
        "since": since.isoformat(),
        "totals": {
            "calls": int(totals_row[0] or 0),
            "prompt_tokens": int(totals_row[1] or 0),
            "completion_tokens": int(totals_row[2] or 0),
            "total_tokens": int(totals_row[3] or 0),
            "cost_cny": round(float(totals_row[4] or 0), 6),
        },
        "items": items,
    }


def create_alert_event(
    db: Session,
    *,
    kind: str,
    metric_value: float,
    threshold: float,
    message: str,
    dedup_key: str,
    severity: str = "warning",
    notify_role_codes: list[str] | None = None,
) -> tuple[OpsAlertEvent, bool]:
    """写告警事件并按 dedup_key 幂等触发站内通知；返回 (event, 是否新建)"""
    existing = db.execute(select(OpsAlertEvent).where(OpsAlertEvent.dedup_key == dedup_key)).scalar_one_or_none()
    if existing is not None:
        return existing, False

    event = OpsAlertEvent(
        kind=kind[:40],
        severity=severity[:16],
        metric_value=float(metric_value),
        threshold=float(threshold),
        message=message[:500],
        dedup_key=dedup_key[:160],
    )
    db.add(event)
    try:
        db.flush()
    except Exception:  # noqa: BLE001 并发唯一冲突时读取已有记录
        db.rollback()
        existing = db.execute(select(OpsAlertEvent).where(OpsAlertEvent.dedup_key == dedup_key)).scalar_one_or_none()
        if existing is not None:
            return existing, False
        raise

    try:
        from backend.app.notify.service import notify_many, resolve_recipient_ids

        recipients = resolve_recipient_ids(
            db,
            role_codes=notify_role_codes or ["super_admin", "admin", "finance"],
        )
        notify_many(
            db,
            recipients,
            commit=False,
            type="cost_alert" if kind.startswith(("daily_", "monthly_", "case_cost")) else "drift_alert",
            title=message[:120],
            body=message,
            link_url="/ops-insights",
            dedup_key=f"alert:{dedup_key}",
        )
    except Exception as e:  # noqa: BLE001 告警通知失败不回滚告警事件本身
        logger.warning("alert_notify_failed", kind=kind, error=str(e)[:120])
    db.commit()
    return event, True


def check_cost_budgets(db: Session, settings=None, *, case_id: str | None = None) -> dict[str, Any]:
    """检查日/月费用预算与单案成本阈值；超阈落告警并通知（幂等去重）"""
    from backend.app.core.config import get_settings

    s = settings or get_settings()
    today = _today_start()
    month_start = today.replace(day=1)
    daily_cost = sum_cost_between(db, today)
    monthly_cost = sum_cost_between(db, month_start)
    day_key = today.strftime("%Y%m%d")
    month_key = today.strftime("%Y%m")
    breaches: list[dict[str, Any]] = []

    checks: list[tuple[str, str, float, float, str]] = []
    daily_budget = float(s.llm_daily_cost_budget_cny or 0)
    monthly_budget = float(s.llm_monthly_cost_budget_cny or 0)
    case_budget = float(s.case_cost_alert_cny or 0)
    if daily_budget > 0:
        checks.append(
            (
                "daily_cost_budget",
                f"daily_budget:{day_key}",
                daily_cost,
                daily_budget,
                f"LLM 日费用预算超阈：已发生 {daily_cost:.4f} 元 / 预算 {daily_budget:.2f} 元",
            )
        )
    if monthly_budget > 0:
        checks.append(
            (
                "monthly_cost_budget",
                f"monthly_budget:{month_key}",
                monthly_cost,
                monthly_budget,
                f"LLM 月费用预算超阈：本月已发生 {monthly_cost:.4f} 元 / 预算 {monthly_budget:.2f} 元",
            )
        )

    for kind, dkey, val, thr, msg in checks:
        if val >= thr:
            _, created = create_alert_event(db, kind=kind, metric_value=val, threshold=thr, message=msg, dedup_key=dkey)
            breaches.append({"kind": kind, "value": round(val, 6), "threshold": thr, "alert_created": created})

    case_costs: list[dict[str, Any]] = []
    if case_budget > 0:
        if case_id:
            c_cost = sum_cost_between(db, datetime.utcnow() - timedelta(days=30), case_id=case_id)
            case_costs.append({"case_id": case_id, "cost_cny": round(c_cost, 6)})
            if c_cost >= case_budget:
                _, created = create_alert_event(
                    db,
                    kind="case_cost_alert",
                    metric_value=c_cost,
                    threshold=case_budget,
                    message=f"单案 LLM 成本超阈：案件 {case_id} 成本 {c_cost:.4f} 元（阈值 {case_budget:.2f} 元）",
                    dedup_key=f"case_cost:{case_id}:{day_key}",
                )
                breaches.append(
                    {
                        "kind": "case_cost_alert",
                        "case_id": case_id,
                        "value": round(c_cost, 6),
                        "threshold": case_budget,
                        "alert_created": created,
                    }
                )
        else:
            top = get_cost_summary(db, days=1, group_by="case")["items"]
            for item in top:
                if item["key"] != "(未关联)" and item["cost_cny"] >= case_budget:
                    case_costs.append({"case_id": item["key"], "cost_cny": item["cost_cny"]})
                    _, created = create_alert_event(
                        db,
                        kind="case_cost_alert",
                        metric_value=item["cost_cny"],
                        threshold=case_budget,
                        message=f"单案 LLM 成本超阈：案件 {item['key']} 当日成本 {item['cost_cny']:.4f} 元（阈值 {case_budget:.2f} 元）",
                        dedup_key=f"case_cost:{item['key']}:{day_key}",
                    )
                    breaches.append(
                        {
                            "kind": "case_cost_alert",
                            "case_id": item["key"],
                            "value": item["cost_cny"],
                            "threshold": case_budget,
                            "alert_created": created,
                        }
                    )

    return {
        "daily_cost_cny": round(daily_cost, 6),
        "monthly_cost_cny": round(monthly_cost, 6),
        "budgets_cny": {"daily": daily_budget, "monthly": monthly_budget, "per_case": case_budget},
        "case_costs": case_costs,
        "breaches": breaches,
    }


def enforce_cost_budget(db: Session | None = None, settings=None) -> None:
    """LLM 调用前成本预算硬拦截（超限抛 LLM_BUDGET_EXCEEDED；DB 不可用时降级放行不阻断业务）"""
    from backend.app.core.config import get_settings

    s = settings or get_settings()
    daily_budget = float(getattr(s, "llm_daily_cost_budget_cny", 0) or 0)
    monthly_budget = float(getattr(s, "llm_monthly_cost_budget_cny", 0) or 0)
    if daily_budget <= 0 and monthly_budget <= 0:
        return
    global _DAILY_COST_CACHE
    now_ts = time.time()
    if now_ts - _DAILY_COST_CACHE[0] < 15 and daily_budget > 0:
        daily_cost = _DAILY_COST_CACHE[1]
    else:
        try:
            if db is not None:
                daily_cost = sum_cost_between(db, _today_start())
            else:
                from backend.app.db.session import get_session_sync

                sess = get_session_sync()
                try:
                    daily_cost = sum_cost_between(sess, _today_start())
                finally:
                    sess.close()
            _DAILY_COST_CACHE = (now_ts, daily_cost)
        except Exception:  # noqa: BLE001 表不存在/DB 不可达时不因成本统计阻断调用
            return
    if daily_budget > 0 and daily_cost >= daily_budget:
        raise DomainError(
            f"LLM 日费用预算已达上限（{daily_cost:.2f}/{daily_budget:.2f} 元），已暂停公域模型调用",
            code="LLM_BUDGET_EXCEEDED",
        )
    if monthly_budget > 0:
        try:
            if db is not None:
                monthly_cost = sum_cost_between(db, _today_start().replace(day=1))
            else:
                from backend.app.db.session import get_session_sync

                sess = get_session_sync()
                try:
                    monthly_cost = sum_cost_between(sess, _today_start().replace(day=1))
                finally:
                    sess.close()
            if monthly_cost >= monthly_budget:
                raise DomainError(
                    f"LLM 月费用预算已达上限（{monthly_cost:.2f}/{monthly_budget:.2f} 元）",
                    code="LLM_BUDGET_EXCEEDED",
                )
        except DomainError:
            raise
        except Exception:  # noqa: BLE001
            return
