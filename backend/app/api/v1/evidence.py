"""R3-02 证据上传入卷 API（UX-02 / DATA-03）

端点均强制行级案件权限（can_access_case）：非案件成员上传/查看/重试/下载一律 403。
原件下载复用 `/cases/{case_id}/documents/{doc_id}/download`（同样强制行级权限与审计）。
"""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError, PermissionDeniedError, gen_id
from backend.app.db.session import get_db
from backend.app.evidence.service import (
    EVIDENCE_STATUS_LABELS,
    dispatch_evidence_pipeline,
    infer_evidence_category,
    validate_upload,
)
from backend.app.models import Case, CaseDocument, DataLevel, EvidenceItem, User
from backend.app.rbac.service import can_access_case
from backend.app.storage import minio_store

router = APIRouter(tags=["证据入卷"])

_SAFE_NAME = re.compile(r"[^0-9A-Za-z\u4e00-\u9fa5._-]+")
MAX_EVIDENCE_TYPE_LEN = 32


def _require_case(db: Session, user: User, case_id: str, request: Request, *, write: bool = False) -> Case:
    if not can_access_case(db, user, case_id, write=write):
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action="EVIDENCE_ACCESS_DENIED",
            resource_type="case",
            resource_id=case_id,
            result="denied",
        )
        db.commit()
        raise PermissionDeniedError("无权访问该案件")
    case = db.get(Case, case_id)
    if not case:
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")
    return case


def _get_ev_or_404(db: Session, evidence_id: str) -> EvidenceItem:
    ev = db.get(EvidenceItem, evidence_id)
    if not ev:
        raise DomainError("证据入卷记录不存在", code="EVIDENCE_NOT_FOUND")
    return ev


def _ev_view(ev: EvidenceItem, doc: CaseDocument, dispatch_mode: str | None = None) -> dict:
    structured = {}
    if ev.structured_json:
        try:
            structured = json.loads(ev.structured_json)
        except json.JSONDecodeError:
            structured = {}
    text = doc.ocr_text_sanitized or ""
    view = {
        "id": ev.id,
        "case_id": ev.case_id,
        "document_id": doc.id,
        "filename": doc.filename,
        "content_type": doc.content_type,
        "size_bytes": doc.size_bytes,
        "title": ev.title,
        "evidence_type": ev.evidence_type,
        "status": ev.status,
        "status_label": EVIDENCE_STATUS_LABELS.get(ev.status, ev.status),
        "progress": ev.progress,
        "confidence": ev.confidence,
        "needs_review": bool(ev.needs_review),
        "structured": structured,
        "page_count": ev.page_count,
        "ocr_provider": ev.ocr_provider,
        "error_message": ev.error_message,
        "attempts": ev.attempts,
        "ocr_preview": text[:600] if ev.status in ("completed", "needs_review") else None,
        "created_at": ev.created_at.isoformat() if ev.created_at else None,
        "updated_at": ev.updated_at.isoformat() if ev.updated_at else None,
    }
    if dispatch_mode is not None:
        view["dispatch_mode"] = dispatch_mode
    return view


@router.post("/cases/{case_id}/evidence/upload", summary="上传材料并触发 OCR 结构化入卷（PDF/图片）")
async def upload_evidence(
    case_id: str,
    request: Request,
    file: UploadFile = File(...),
    title: str | None = Form(None),
    evidence_type: str | None = Form(None),
    sync: bool = Query(False, description="同步执行入卷流水线（小文件/调试；默认 Celery 队列失败自动内联）"),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    _require_case(db, user, case_id, request, write=True)
    data = await file.read()
    safe_name, _suffix = validate_upload(file.filename or "unnamed", data)

    doc_id = gen_id("doc_")
    object_key = minio_store.tenant_scoped_key(f"cases/{case_id}/{doc_id}_{_SAFE_NAME.sub('_', safe_name)[:120]}")
    content_type = file.content_type or "application/octet-stream"
    minio_store.put_encrypted(object_key, data, content_type)

    doc = CaseDocument(
        id=doc_id,
        case_id=case_id,
        filename=safe_name,
        object_key=object_key,
        content_type=content_type,
        size_bytes=len(data),
        level=DataLevel.SECRET,
        summary=None,
    )
    db.add(doc)
    ev_type = (evidence_type or "").strip()[:MAX_EVIDENCE_TYPE_LEN] or infer_evidence_category("", safe_name)
    ev = EvidenceItem(
        id=gen_id("evd_"),
        case_id=case_id,
        document_id=doc_id,
        title=(title or "").strip()[:255] or safe_name,
        evidence_type=ev_type,
        status="pending",
        progress=0,
        created_by=user.id,
    )
    db.add(ev)
    db.flush()
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="EVIDENCE_UPLOAD",
        resource_type="evidence_item",
        resource_id=ev.id,
        detail={"case_id": case_id, "document_id": doc_id, "filename": safe_name, "size": len(data)},
    )
    db.commit()

    mode = dispatch_evidence_pipeline(ev.id, sync=sync, trace_id=request.state.trace_id)
    db.expire_all()
    ev = _get_ev_or_404(db, ev.id)
    doc = db.get(CaseDocument, doc_id)
    assert doc is not None
    return _ev_view(ev, doc, dispatch_mode=mode)


@router.get("/cases/{case_id}/evidence", summary="案件证据清单（含 OCR 进度/置信度/结构化结果）")
def list_case_evidence(
    case_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    _require_case(db, user, case_id, request, write=False)
    rows = db.execute(
        select(EvidenceItem, CaseDocument)
        .join(CaseDocument, CaseDocument.id == EvidenceItem.document_id)
        .where(EvidenceItem.case_id == case_id)
        .order_by(EvidenceItem.created_at.desc())
    ).all()
    return {"items": [_ev_view(ev, doc) for ev, doc in rows]}


@router.get("/evidence/{evidence_id}", summary="查询单条入卷任务进度（前端轮询）")
def get_evidence(
    evidence_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    ev = _get_ev_or_404(db, evidence_id)
    _require_case(db, user, ev.case_id, request, write=False)
    doc = db.get(CaseDocument, ev.document_id)
    assert doc is not None
    return _ev_view(ev, doc)


@router.post("/evidence/{evidence_id}/retry", summary="重试失败的入卷任务（复用已加密原件）")
def retry_evidence(
    evidence_id: str,
    request: Request,
    sync: bool = Query(False, description="同步执行重试"),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    ev = _get_ev_or_404(db, evidence_id)
    _require_case(db, user, ev.case_id, request, write=True)
    if ev.status != "failed":
        raise DomainError("仅入卷失败的记录可重试", code="EVIDENCE_RETRY_STATE_INVALID")
    ev.status = "pending"
    ev.progress = 0
    ev.error_message = None
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="EVIDENCE_RETRY",
        resource_type="evidence_item",
        resource_id=ev.id,
        detail={"case_id": ev.case_id, "previous_attempts": ev.attempts},
    )
    db.commit()

    mode = dispatch_evidence_pipeline(ev.id, sync=sync, trace_id=request.state.trace_id)
    db.expire_all()
    ev = _get_ev_or_404(db, ev.id)
    doc = db.get(CaseDocument, ev.document_id)
    assert doc is not None
    return _ev_view(ev, doc, dispatch_mode=mode)
