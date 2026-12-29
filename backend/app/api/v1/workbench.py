"""律师工作台 API（SPEC 阶段四：待办审批队列 / 案件详情聚合 / 终审操作 / 发起编排）"""

from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import ensure_lawyer_approved, require_perms
from backend.app.audit.service import write_audit
from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError, PermissionDeniedError, gen_id, utcnow
from backend.app.db.session import get_db
from backend.app.models import AgentRun, Case, DocumentVersion, DocumentWorkspace, User

router = APIRouter(tags=["工作台"])

AGENTS_OF_DETAIL = [
    "IntakeAgent",
    "FactAgent",
    "ResearchAgent",
    "RiskAgent",
    "DraftAgent",
    "RedTeamAgent",
    "QAGateAgent",
    "LawyerDeskAgent",
]


def _latest_agent_result(db: Session, case_id: str, agent_name: str) -> dict | None:
    row = db.execute(
        select(AgentRun.result_json)
        .where(
            AgentRun.case_id == case_id,
            AgentRun.agent_name == agent_name,
            AgentRun.status == "success",
        )
        .order_by(AgentRun.started_at.desc())
        .limit(1)
    ).scalar()
    if not row:
        return None
    try:
        payload = json.loads(row)
    except (ValueError, TypeError):
        return None
    for key in (
        "intake_result",
        "fact_result",
        "research_result",
        "risk_result",
        "draft_result",
        "redteam_result",
        "gate_result",
        "lawyer_result",
        "delivery_result",
    ):
        if key in payload:
            return payload[key]
    return payload


@router.get("/workbench/queue", summary="待办审批队列（律师终审 interrupt 暂停中的案件）")
def queue(user: User = Depends(require_perms("case:approve")), db: Session = Depends(get_db)):
    runs = db.execute(
        select(AgentRun)
        .where(AgentRun.agent_name == "LawyerDeskAgent")
        .order_by(AgentRun.case_id, AgentRun.started_at.desc())
    ).scalars()
    latest_by_case: dict[str, tuple[AgentRun, dict]] = {}
    for r in runs:
        if r.case_id in latest_by_case:
            continue
        try:
            payload = json.loads(r.result_json or "{}")
        except (ValueError, TypeError):
            continue
        latest_by_case[r.case_id] = (r, payload)

    try:
        from backend.app.metrics import QUEUE_DEPTH

        QUEUE_DEPTH.set(len([1 for _, p in latest_by_case if (p.get("lawyer_result") or {}).get("awaiting_review")]))
    except Exception:  # noqa: BLE001, S110
        pass

    queue_items = []
    for case_id, (r, payload) in latest_by_case.items():
        lawyer = payload.get("lawyer_result") or {}
        delivered = db.execute(
            select(AgentRun.id)
            .where(
                AgentRun.case_id == case_id,
                AgentRun.agent_name == "DeliveryAgent",
                AgentRun.status == "success",
            )
            .limit(1)
        ).scalar()
        if lawyer.get("awaiting_review") and not delivered:
            case = db.get(Case, case_id)
            queue_items.append(
                {
                    "kind": "case_review",
                    "queue_key": case_id,
                    "case_id": case_id,
                    "case_no": case.case_no if case else None,
                    "title": case.title if case else None,
                    "risk_level": case.risk_level if case else None,
                    "awaiting_since": r.started_at.isoformat() if r.started_at else None,
                }
            )
    from backend.app.api.v1.digital_staff import open_handoffs_for_queue

    queue_items.extend(open_handoffs_for_queue(db, user))
    try:
        from backend.app.metrics import QUEUE_DEPTH

        QUEUE_DEPTH.set(len(queue_items))
    except Exception:  # noqa: BLE001, S110
        pass
    return {"items": queue_items, "total": len(queue_items)}


@router.get("/workbench/cases/{case_id}", summary="案件详情聚合（事实/时间轴/风险/草稿/溯源/门禁报告）")
def case_detail(
    case_id: str, request: Request, user: User = Depends(require_perms("case:read")), db: Session = Depends(get_db)
):
    from backend.app.rbac.service import can_access_case

    case = db.get(Case, case_id)
    if not case:
        # 兼容按案件编号查询（同样强制行级权限校验）
        case = db.execute(select(Case).where(Case.case_no == case_id)).scalar_one_or_none()
    if not case:
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")
    if not can_access_case(db, user, case.id):
        write_audit(
            db,
            trace_id=getattr(request.state, "trace_id", ""),
            actor_id=user.id,
            action="CASE_ACCESS_DENIED",
            resource_type="case",
            resource_id=case.id,
            result="denied",
        )
        db.commit()
        raise PermissionDeniedError("无权访问该案件")
    ws = _latest_workspace(db, case.id)
    detail = {
        "case_id": case.id,
        "case_no": case.case_no,
        "title": case.title,
        "status": case.status,
        "risk_level": case.risk_level,
        "force_manual": case.force_manual,
        "agents": {},
        "delivery": _latest_agent_result(db, case_id, "DeliveryAgent"),
        "content_sha256": _candidate_hash(
            ws, (_latest_agent_result(db, case_id, "DraftAgent") or {}).get("content") or ""
        ),
        "workspace_id": ws.id if ws else None,
    }
    for agent in AGENTS_OF_DETAIL:
        detail["agents"][agent] = _latest_agent_result(db, case_id, agent)
    return detail


class ApproveRequest(BaseModel):
    action: str = Field(..., description="approved / rejected")
    comments: str = Field("", description="批注（驳回必填）")
    reviewer_id: str = Field("", description="终审人（留空取当前用户）")
    expected_content_sha256: str = Field("", description="律师审阅的终稿SHA-256，生产环境 approved 时必填")


def _ws_final_valid(ws: DocumentWorkspace) -> bool:
    return bool(
        ws.status == "finalized"
        and ws.final_content_sha256
        and ws.content_sha256 == ws.final_content_sha256
        and hashlib.sha256(ws.content.encode("utf-8")).hexdigest() == ws.content_sha256
    )


def _candidate_hash(ws: DocumentWorkspace | None, draft_content: str) -> str:
    if ws is not None and _ws_final_valid(ws):
        return ws.final_content_sha256
    if ws is not None:
        return hashlib.sha256(ws.content.encode("utf-8")).hexdigest()
    return hashlib.sha256(draft_content.encode("utf-8")).hexdigest()


def _latest_workspace(db: Session, case_id: str, *, for_update: bool = False) -> DocumentWorkspace | None:
    stmt = (
        select(DocumentWorkspace)
        .where(DocumentWorkspace.case_id == case_id)
        .order_by(DocumentWorkspace.updated_at.desc(), DocumentWorkspace.created_at.desc())
        .limit(1)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalars().first()


def _ensure_version_snapshot(db: Session, ws: DocumentWorkspace, user_id: str) -> DocumentVersion:
    ver = db.execute(
        select(DocumentVersion).where(DocumentVersion.workspace_id == ws.id, DocumentVersion.version == ws.version)
    ).scalar_one_or_none()
    if ver is None:
        ver = DocumentVersion(
            workspace_id=ws.id,
            version=ws.version,
            content=ws.content,
            content_sha256=ws.content_sha256,
            note="终审锁定版本快照",
            created_by=user_id,
        )
        db.add(ver)
        db.flush()
    return ver


def _graph_snapshot_values(compiled, config: dict) -> dict:
    try:
        snapshot = compiled.get_state(config)
    except Exception:  # noqa: BLE001 快照读取失败时回退数据库草稿查询
        return {}
    values = getattr(snapshot, "values", None)
    return values if isinstance(values, dict) else {}


@router.post("/workbench/cases/{case_id}/approve", summary="律师终审（通过/驳回，恢复编排执行）")
def approve(
    case_id: str,
    body: ApproveRequest,
    request: Request,
    user: User = Depends(require_perms("case:approve")),
    db: Session = Depends(get_db),
):
    ensure_lawyer_approved(user)  # 待复核律师不能终审
    if body.action not in ("approved", "rejected"):
        raise DomainError("非法终审动作", code="INVALID_ACTION")
    if body.action == "rejected" and not body.comments.strip():
        raise DomainError("驳回必须填写批注", code="COMMENTS_REQUIRED")

    trace_id = getattr(request.state, "trace_id", None)
    expected = body.expected_content_sha256.strip()
    case = db.get(Case, case_id)
    if not case:
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")

    from langgraph.types import Command

    from orchestrator.graph import get_compiled_graph

    compiled = get_compiled_graph()
    config = {"configurable": {"thread_id": f"case-{case_id}"}}

    decision = {
        "action": body.action,
        "comments": body.comments.strip(),
        "reviewer_id": body.reviewer_id or user.id,
    }
    warnings: list[str] = []
    ws: DocumentWorkspace | None = None

    if body.action == "approved":
        if get_settings().is_production and not expected:
            write_audit(
                db,
                trace_id=trace_id,
                actor_id=user.id,
                action="LAWYER_APPROVE_REJECTED_HASH_MISMATCH",
                resource_type="case",
                resource_id=case_id,
                result="denied",
                detail={"reason": "EXPECTED_HASH_REQUIRED_IN_PROD"},
            )
            db.commit()
            raise DomainError("生产环境终审通过必须提供 expected_content_sha256", code="EXPECTED_HASH_REQUIRED")

        values = _graph_snapshot_values(compiled, config)
        gate = values.get("gate_result")
        if isinstance(gate, dict) and gate.get("passed") is False:
            write_audit(
                db,
                trace_id=trace_id,
                actor_id=user.id,
                action="LAWYER_APPROVE_REJECTED_GATE",
                resource_type="case",
                resource_id=case_id,
                result="denied",
                detail={"failed_gates": gate.get("failed_gates") or []},
            )
            db.commit()
            raise DomainError("质量门禁未通过，禁止终审交付", code="GATE_NOT_PASSED")

        ws = _latest_workspace(db, case_id, for_update=True)
        draft_fallback = _latest_agent_result(db, case_id, "DraftAgent") or {}
        graph_draft = values.get("draft_result") if isinstance(values.get("draft_result"), dict) else {}
        draft_content = graph_draft.get("content") or draft_fallback.get("content") or ""
        draft_doc_type = graph_draft.get("doc_type") or draft_fallback.get("doc_type") or "indictment"

        candidate_hash = _candidate_hash(ws, draft_content)

        if expected and expected != candidate_hash:
            # 回滚可能未提交的锁变更；只提交拒绝审计，绝不 resume、绝不产生 delivery_id
            db.rollback()
            write_audit(
                db,
                trace_id=trace_id,
                actor_id=user.id,
                action="LAWYER_APPROVE_REJECTED_HASH_MISMATCH",
                resource_type="case",
                resource_id=case_id,
                result="denied",
                detail={
                    "expected_content_sha256": expected,
                    "actual_content_sha256": candidate_hash,
                    "workspace_id": ws.id if ws else None,
                },
            )
            db.commit()
            raise DomainError("终稿哈希与当前待交付终稿不一致，禁止交付", code="FINAL_HASH_MISMATCH")

        if ws is None:
            ws = DocumentWorkspace(
                case_id=case_id,
                title=(case.title or "案件终稿")[:255],
                doc_type=draft_doc_type,
                content=draft_content,
                version=1,
                status="draft",
                content_sha256=candidate_hash,
                created_by=user.id,
            )
            db.add(ws)
            db.flush()
        ws.content_sha256 = hashlib.sha256(ws.content.encode("utf-8")).hexdigest()
        ver = _ensure_version_snapshot(db, ws, user.id)
        ws.status = "finalized"
        ws.final_version_id = ver.id
        ws.final_content_sha256 = ws.content_sha256
        ws.finalized_by = user.id
        ws.finalized_at = utcnow()

        if not expected:
            warnings.append("未传 expected_content_sha256，已按服务端当前锁定终稿哈希放行（非生产兼容模式）")

        write_audit(
            db,
            trace_id=trace_id,
            actor_id=user.id,
            action="DOC_WS_FINALIZE",
            resource_type="document_workspace",
            resource_id=ws.id,
            detail={
                "case_id": case_id,
                "version": ws.version,
                "content_sha256": ws.final_content_sha256,
                "version_id": ws.final_version_id,
                "source": "workbench_approve",
            },
        )
        decision.update(
            {
                "workspace_id": ws.id,
                "final_version_id": ws.final_version_id,
                "final_content_sha256": ws.final_content_sha256,
                "expected_content_sha256": expected or ws.final_content_sha256,
            }
        )

    write_audit(
        db,
        trace_id=trace_id,
        actor_id=user.id,
        action="LAWYER_APPROVED" if body.action == "approved" else "LAWYER_REJECTED",
        resource_type="case",
        resource_id=case_id,
        detail={
            "comments": body.comments[:200],
            "reviewer_id": body.reviewer_id or user.id,
            **({"final_content_sha256": ws.final_content_sha256, "workspace_id": ws.id} if ws else {}),
        },
    )
    db.commit()

    try:
        result = compiled.invoke(Command(resume=decision), config=config)
    except Exception as e:
        raise DomainError(f"编排恢复失败: {e}", code="RESUME_FAILED") from e

    delivery = result.get("delivery_result") or {}
    delivered = bool(delivery.get("delivery_id"))
    # CRM 回访自动化：交付成功后自动创建 3 日内回访任务（幂等）
    followup_id = None
    if delivered:
        try:
            from backend.app.crm.service import create_followup_for_case

            fup = create_followup_for_case(db, case_id, assigned_to=user.id)
            followup_id = fup.id
        except Exception:  # noqa: BLE001 回访失败不阻断交付主流程
            followup_id = None
    try:
        from backend.app.metrics import PIPELINE_OUTCOME

        PIPELINE_OUTCOME.labels("delivered" if delivered else "rejected").inc()
    except Exception:  # noqa: BLE001, S110
        pass
    db.refresh(case)
    case_status = (result.get("caseops_result") or {}).get("case_status") or (
        case.status.value if hasattr(case.status, "value") else str(case.status)
    )
    return {
        "case_id": case_id,
        "action": body.action,
        "delivered": delivered,
        "delivery_id": delivery.get("delivery_id"),
        "content_sha256": delivery.get("content_sha256"),
        "workspace_id": delivery.get("workspace_id") or (ws.id if ws else None),
        "doc_version_id": delivery.get("doc_version_id"),
        "case_status": case_status,
        "agents_done": result.get("agents_done", []),
        "followup_id": followup_id,
        "warnings": warnings,
    }


class StartRequest(BaseModel):
    description: str = Field(..., min_length=10, description="委托描述")
    doc_type: str = Field("indictment")
    level: str = Field("secret", pattern="^(public|internal|secret)$", description="数据密级；默认涉密拒绝公域模型")


@router.post("/workbench/cases/start", summary="发起案件编排（异步任务，至律师终审暂停）")
def start_case(body: StartRequest, user: User = Depends(require_perms("case:write")), db: Session = Depends(get_db)):
    ensure_lawyer_approved(user)  # 待复核律师不能接案
    from backend.app.crypto.service import classify_text, ensure_case_llm_allowed

    # 在任何案件落库/入队/LLM 调用前执行密级门禁，杜绝 SECRET 默认建案走公域 IntakeAgent
    ensure_case_llm_allowed(body.level)
    if classify_text(body.description) == "secret":
        raise DomainError(
            "委托描述含身份证号/银行卡号等涉密字段，请先脱敏后再提交非涉密编排",
            code="SECRET_MODEL_UNAVAILABLE",
        )
    case_id = gen_id("case_")
    trace_id = gen_id("trc_")

    # 工作台录入统一挂「工作台录入客户」（客户实名信息由后续 intake 核验补充）
    from backend.app.crypto.service import encrypt_field
    from backend.app.models import Client

    client = db.execute(
        select(Client).where(Client.name_encrypted == encrypt_field("工作台录入客户"))
    ).scalar_one_or_none()
    if not client:
        client = Client(name_encrypted=encrypt_field("工作台录入客户"), level="secret")
        db.add(client)
        db.flush()

    case = Case(
        id=case_id,
        client_id=client.id,
        case_no=f"ZJL-WB-{gen_id()[:8]}",
        title=body.description[:40],
        status="intake",
        risk_level="medium",
        force_manual=False,
        level=body.level,
    )
    db.add(case)
    db.commit()

    # 异步编排：Celery 任务执行 16 Agent 主图（检查点在 Postgres，跨进程可恢复）
    from worker.tasks import run_case_pipeline

    task = run_case_pipeline.apply_async(
        kwargs={
            "case_id": case_id,
            "trace_id": trace_id,
            "client_input": {"description": body.description},
            "doc_type": body.doc_type,
        }
    )
    return {"case_id": case_id, "case_no": case.case_no, "queued": True, "task_id": getattr(task, "id", None)}
