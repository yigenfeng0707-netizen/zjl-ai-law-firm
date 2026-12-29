"""Celery 任务定义（阶段二 16 Agent 的执行入口）"""

from __future__ import annotations

import structlog

from worker.celery_app import celery_app, dead_letter_handler

logger = structlog.get_logger()


class PipelineTask(celery_app.Task):
    """重试耗尽 → 死信队列（审计 + 降级人工）"""

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        logger.error("pipeline_dead_letter", task=self.name, task_id=task_id, error=str(exc)[:300])
        try:
            dead_letter_handler.apply_async(
                kwargs={
                    "task_name": self.name,
                    "payload": {"args": args, "kwargs": kwargs},
                    "reason": str(exc)[:500],
                },
                queue="zjl.dlq",
            )
        except Exception as e:  # noqa: BLE001 死信投递失败仅记录
            logger.error("dead_letter_dispatch_failed", error=str(e)[:200])
        return super().on_failure(exc, task_id, args, kwargs, einfo)


@celery_app.task(
    name="worker.tasks.run_case_pipeline",
    bind=True,
    base=PipelineTask,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=60,
    max_retries=3,
    # 真实 LLM 管道 5-9 分钟，默认 300s 会被硬超时 SIGKILL
    soft_time_limit=1500,
    time_limit=1800,
)
def run_case_pipeline(
    self, case_id: str, trace_id: str = "", client_input: dict | None = None, doc_type: str = "indictment"
) -> dict:
    """案件编排任务：16 Agent 生产主图（幂等 + 重试 + 死信）

    流程终点：
    - 正常：律师终审 interrupt 处暂停（等待审批 API 恢复）
    - 降级：human_degrade → case_ops 标记 blocked
    """
    from backend.app.observability.context import current_case_id, current_trace_id

    eff_trace = trace_id or f"trc_{case_id}"
    current_trace_id.set(eff_trace)
    current_case_id.set(case_id)
    logger.info("pipeline_start", case_id=case_id, trace_id=eff_trace, attempt=self.request.retries + 1)

    from backend.app.db.session import get_session_sync
    from backend.app.models import Case

    db = get_session_sync()
    try:
        case_row = db.get(Case, case_id, execution_options={"skip_tenant_filter": True})
        case_tid = case_row.tenant_id if case_row else "default"
    finally:
        db.close()

    from backend.app.tenant.context import tenant_context

    with tenant_context(case_tid or "default"):
        return _run_case_pipeline_in_tenant(self, case_id, trace_id, client_input, doc_type)


def _run_case_pipeline_in_tenant(self, case_id: str, trace_id: str, client_input: dict | None, doc_type: str) -> dict:
    from backend.app.core.utils import DomainError
    from backend.app.crypto.service import ensure_case_llm_allowed
    from backend.app.db.session import get_session_sync
    from backend.app.models import Case

    db = get_session_sync()
    try:
        case_row = db.get(Case, case_id)
        if case_row is None:
            logger.error("pipeline_case_missing", case_id=case_id)
            return {"case_id": case_id, "status": "case_not_found", "rejected": True}
        try:
            ensure_case_llm_allowed(case_row.level)
        except DomainError as e:
            case_row.status = "blocked"
            db.commit()
            from backend.app.audit.service import write_audit

            write_audit(
                db,
                trace_id=trace_id or f"trc_{case_id}",
                actor_id=None,
                action="PIPELINE_SECRET_REJECTED",
                resource_type="case",
                resource_id=case_id,
                detail={"level": str(getattr(case_row.level, "value", case_row.level)), "reason": str(e)[:200]},
            )
            db.commit()
            logger.warning("pipeline_secret_rejected", case_id=case_id, code=e.code)
            return {"case_id": case_id, "status": "rejected_secret", "rejected": True, "degraded": False}
    finally:
        db.close()

    try:
        from orchestrator.graph import CaseGraphState, get_compiled_graph, run_with_resume

        state: CaseGraphState = {
            "case_id": case_id,
            "trace_id": trace_id or f"trc_{case_id}",
            "client_input": client_input or {},
            "doc_type": doc_type,
            "agents_done": [],
            "redteam_rounds": 0,
        }
        from backend.app.observability.tracing import start_span

        compiled = get_compiled_graph()
        with start_span(
            "celery.run_case_pipeline",
            {"case_id": case_id, "task.name": "run_case_pipeline"},
            trace_id=state["trace_id"],
        ):
            result = run_with_resume(compiled, state, thread_id=f"case-{case_id}")
        summary = _summarize(result)
        _emit_pipeline_notifications(case_id, summary, result, state["trace_id"])
        return {
            "case_id": case_id,
            "status": summary,
            "agents_done": result.get("agents_done", []),
            "degraded": result.get("degraded_to_human", False),
            "awaiting_lawyer": _awaiting_lawyer(result),
        }
    except Exception as exc:
        logger.error("pipeline_failed", case_id=case_id, error=str(exc)[:300])
        raise self.retry(exc=exc) from exc


@celery_app.task(
    name="worker.tasks.resume_case_pipeline",
    bind=True,
    base=PipelineTask,
    max_retries=1,
    soft_time_limit=600,
    time_limit=900,
)
def resume_case_pipeline(self, case_id: str, decision: dict) -> dict:
    """律师终审后恢复编排（interrupt 恢复：注入审批决定）"""
    logger.info("pipeline_resume", case_id=case_id, action=decision.get("action"))
    from backend.app.db.session import get_session_sync
    from backend.app.models import Case
    from backend.app.tenant.context import tenant_context

    db = get_session_sync()
    try:
        case_row = db.get(Case, case_id, execution_options={"skip_tenant_filter": True})
        case_tid = case_row.tenant_id if case_row else "default"
    finally:
        db.close()

    with tenant_context(case_tid or "default"):
        return _resume_case_pipeline_in_tenant(self, case_id, decision)


def _resume_case_pipeline_in_tenant(self, case_id: str, decision: dict) -> dict:
    try:
        from langgraph.types import Command

        from orchestrator.graph import get_compiled_graph

        compiled = get_compiled_graph()
        config = {"configurable": {"thread_id": f"case-{case_id}"}}
        result = compiled.invoke(Command(resume=decision), config=config)
        if (result.get("delivery_result") or {}).get("delivery_id"):
            try:
                from backend.app.notify.service import notify_case_event

                notify_case_event(
                    case_id,
                    type="task_completed",
                    title="案件已终审交付",
                    body="终审通过，交付物已生成。",
                    dedup_key=f"task_completed:{case_id}:resume",
                )
            except Exception:  # noqa: BLE001, S110 通知失败不阻断编排结果返回
                pass
        return {
            "case_id": case_id,
            "status": _summarize(result),
            "agents_done": result.get("agents_done", []),
            "delivered": bool((result.get("delivery_result") or {}).get("delivery_id")),
        }
    except Exception as exc:
        logger.error("pipeline_resume_failed", case_id=case_id, error=str(exc)[:300])
        raise self.retry(exc=exc) from exc


def _summarize(result: dict) -> str:
    if result.get("degraded_to_human"):
        return "degraded_to_human"
    if (result.get("delivery_result") or {}).get("delivery_id"):
        return "delivered"
    if _awaiting_lawyer(result):
        return "awaiting_lawyer_review"
    return "in_progress"


def _awaiting_lawyer(result: dict) -> bool:
    if (result.get("lawyer_result") or {}).get("awaiting_review"):
        return True
    # LangGraph interrupt 在节点 return 前挂起，lawyer_result 尚未写入 state，需从 __interrupt__ 载荷识别终审暂停
    for item in result.get("__interrupt__") or []:
        payload = getattr(item, "value", item)
        if not isinstance(payload, dict) or payload.get("type") == "lawyer_review":
            return True
    return False


@celery_app.task(name="worker.tasks.health_check")
def health_check() -> dict:
    return {"status": "ok"}


@celery_app.task(name="worker.tasks.process_evidence_ingest", max_retries=0)
def process_evidence_ingest(evidence_id: str, trace_id: str = "") -> dict:
    """R3-02 上传入卷流水线（重试由用户在 API 显式触发，失败状态持久化于 evidence_items）"""
    from backend.app.evidence.service import run_evidence_pipeline

    return run_evidence_pipeline(evidence_id, trace_id)


def _emit_pipeline_notifications(case_id: str, summary: str, result: dict, trace_id: str) -> None:
    """编排终态触发 UX-03 通知：待审 / 门禁失败降级 / 任务完成"""
    try:
        from backend.app.notify.service import notify_case_event

        if _awaiting_lawyer(result):
            notify_case_event(
                case_id,
                type="pending_review",
                title="案件待律师终审",
                body="AI 辅助起草与门禁流程已到达人工终审节点，请及时处理。",
                dedup_key=f"pending_review:{case_id}:{trace_id}",
                role_fallback=["lawyer", "managing_partner"],
            )
        elif result.get("degraded_to_human"):
            notify_case_event(
                case_id,
                type="gate_failed",
                title="案件门禁未通过/降级转人工",
                body=f"降级原因：{str(result.get('degrade_reason') or '')[:160]}",
                dedup_key=f"degraded:{case_id}:{trace_id}",
                role_fallback=["lawyer", "qa", "admin"],
            )
        elif summary == "delivered":
            notify_case_event(
                case_id,
                type="task_completed",
                title="案件编排任务已完成",
                body="案件文书已完成自动编排并交付。",
                dedup_key=f"task_completed:{case_id}:{trace_id}",
                role_fallback=["lawyer", "managing_partner"],
            )
    except Exception as e:  # noqa: BLE001 通知异常不反噬主编排结果
        logger.warning("pipeline_notify_failed", case_id=case_id, error=str(e)[:150])


@celery_app.task(name="worker.tasks.dispatch_notification_emails")
def dispatch_notification_emails() -> dict:
    """定时重试待投递/失败邮件（Celery beat 每 60s 触发）"""
    from backend.app.db.session import get_session_sync
    from backend.app.notify.service import send_pending_emails
    from backend.app.tenant.context import cross_tenant_scope

    db = get_session_sync()
    try:
        with cross_tenant_scope():
            return send_pending_emails(db)
    finally:
        db.close()


@celery_app.task(name="worker.tasks.periodic_ops_checks")
def periodic_ops_checks() -> dict:
    """定时预算与线上漂移检查（默认阈值未超样本量不告警）"""
    from backend.app.db.session import get_session_sync
    from backend.app.observability.cost import check_cost_budgets
    from backend.app.observability.drift import run_drift_check
    from backend.app.tenant.context import cross_tenant_scope

    db = get_session_sync()
    try:
        with cross_tenant_scope():
            budget = check_cost_budgets(db)
            drift = run_drift_check(db, days=1)
        return {"cost_breaches": len(budget["breaches"]), "drift_alerts": drift["alerts_created"]}
    finally:
        db.close()
