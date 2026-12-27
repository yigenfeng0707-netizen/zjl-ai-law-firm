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
    logger.info("pipeline_start", case_id=case_id, trace_id=trace_id, attempt=self.request.retries + 1)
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
        compiled = get_compiled_graph()
        result = run_with_resume(compiled, state, thread_id=f"case-{case_id}")
        return {
            "case_id": case_id,
            "status": _summarize(result),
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
    try:
        from langgraph.types import Command

        from orchestrator.graph import get_compiled_graph

        compiled = get_compiled_graph()
        config = {"configurable": {"thread_id": f"case-{case_id}"}}
        result = compiled.invoke(Command(resume=decision), config=config)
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
    if (result.get("lawyer_result") or {}).get("awaiting_review"):
        return "awaiting_lawyer_review"
    return "in_progress"


def _awaiting_lawyer(result: dict) -> bool:
    return bool((result.get("lawyer_result") or {}).get("awaiting_review"))


@celery_app.task(name="worker.tasks.health_check")
def health_check() -> dict:
    return {"status": "ok"}
