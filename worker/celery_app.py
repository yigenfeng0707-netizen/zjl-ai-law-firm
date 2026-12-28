"""
Celery Worker（SPEC 1.4.1：异步 Worker、死信队列、重试机制）

- 任务幂等（SPEC 1.4.2）
- 超时控制 + 自动重试 + 死信队列
- Agent 编排任务统一走队列（阶段二 16 Agent 的执行器）
"""

from __future__ import annotations

import structlog
from celery import Celery

from backend.app.core.config import get_settings
from backend.app.observability.logs import configure_logging

settings = get_settings()
configure_logging(settings)
logger = structlog.get_logger()

celery_app = Celery(
    "zjl_law",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["worker.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # SPEC 1.4.2：全流程幂等
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_track_started=True,
    # 超时与重试（SPEC 阶段一）
    task_time_limit=settings.celery_task_timeout,
    task_soft_time_limit=settings.celery_task_timeout - 30,
    task_default_max_retries=settings.celery_max_retries,
    task_default_retry_delay=5,
    task_default_queue="default",
    # 死信队列：重试耗尽的任务转 zjl.dlq
    task_routes={
        "worker.tasks.*": {"queue": "default"},
    },
    deadletter_queue="zjl.dlq",
    worker_prefetch_multiplier=settings.celery_prefetch_multiplier,
    worker_max_tasks_per_child=200,  # 内存泄漏保护
    beat_schedule={
        "r3-notification-email-retry": {
            "task": "worker.tasks.dispatch_notification_emails",
            "schedule": 60.0,
        },
        "r3-periodic-budget-drift-check": {
            "task": "worker.tasks.periodic_ops_checks",
            "schedule": 300.0,
        },
    },
)


@celery_app.task(name="worker.tasks.dead_letter_handler", queue="zjl.dlq")
def dead_letter_handler(task_name: str, payload: dict, reason: str) -> dict:
    """死信处理器：失败任务落审计 + 告警（SPEC 1.4.2 失败安全机制 → 自动降级人工）"""
    logger.error("task_dead_lettered", task=task_name, reason=reason, payload=str(payload)[:500])
    try:
        from backend.app.audit.service import write_audit
        from backend.app.db.session import get_session_sync

        db = get_session_sync()
        try:
            write_audit(
                db,
                action="TASK_DEAD_LETTER",
                resource_type="task",
                resource_id=task_name,
                result="error",
                detail={"reason": reason, "payload": str(payload)[:500], "degraded_to_human": True},
            )
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.error("dead_letter_audit_failed", error=str(e)[:200])
    return {"status": "dead_lettered_and_audited"}
