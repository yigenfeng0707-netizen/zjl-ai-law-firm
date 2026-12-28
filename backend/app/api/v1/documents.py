"""案件文档端点：上传/列表/下载（MinIO 加密对象存储 + 行级权限，SPEC DATA-01）"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError, PermissionDeniedError, gen_id
from backend.app.db.session import get_db
from backend.app.models import Case, CaseDocument, DataLevel, User
from backend.app.rbac.service import can_access_case
from backend.app.storage import minio_store

router = APIRouter(prefix="/cases", tags=["案件文档"])

ALLOWED_SUFFIX = {".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".txt", ".docx"}
MAX_BYTES = 20 * 1024 * 1024
_SAFE_NAME = re.compile(r"[^0-9A-Za-z\u4e00-\u9fa5._-]+")


def _require_access(db: Session, user: User, case_id: str, request: Request, action: str) -> Case:
    if not can_access_case(db, user, case_id):
        write_audit(
            db,
            trace_id=request.state.trace_id,
            actor_id=user.id,
            action=f"{action}_DENIED",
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


def _doc_view(doc: CaseDocument) -> dict:
    return {
        "id": doc.id,
        "case_id": doc.case_id,
        "filename": doc.filename,
        "content_type": doc.content_type,
        "size_bytes": doc.size_bytes,
        "level": doc.level.value if hasattr(doc.level, "value") else str(doc.level),
        "summary": doc.summary,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
    }


@router.post("/{case_id}/documents", summary="上传案件文档（加密入 MinIO）")
async def upload_document(
    case_id: str,
    request: Request,
    file: UploadFile = File(...),
    summary: str | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    _require_access(db, user, case_id, request, "DOC_UPLOAD")
    filename = Path(file.filename or "unnamed").name
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIX:
        raise DomainError(f"不支持的文档格式：{sorted(ALLOWED_SUFFIX)}")
    data = await file.read()
    if len(data) > MAX_BYTES:
        raise DomainError("文档超过 20MB 限制")
    if not data:
        raise DomainError("文档内容为空")
    safe = _SAFE_NAME.sub("_", filename)[:120]
    doc_id = gen_id("doc_")
    object_key = minio_store.tenant_scoped_key(f"cases/{case_id}/{doc_id}_{safe}")
    minio_store.put_encrypted(object_key, data, file.content_type or "application/octet-stream")
    doc = CaseDocument(
        id=doc_id,
        case_id=case_id,
        filename=filename,
        object_key=object_key,
        content_type=file.content_type or "application/octet-stream",
        size_bytes=len(data),
        level=DataLevel.SECRET,
        summary=summary,
    )
    db.add(doc)
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DOC_UPLOAD",
        resource_type="document",
        resource_id=doc_id,
        detail={"case_id": case_id, "filename": filename, "size": len(data)},
    )
    db.commit()
    db.refresh(doc)
    return _doc_view(doc)


@router.get("/{case_id}/documents", summary="案件文档列表")
def list_documents(
    case_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    _require_access(db, user, case_id, request, "DOC_LIST")
    rows = (
        db.execute(select(CaseDocument).where(CaseDocument.case_id == case_id).order_by(CaseDocument.created_at.desc()))
        .scalars()
        .all()
    )
    return {"items": [_doc_view(d) for d in rows]}


@router.get("/{case_id}/documents/{doc_id}/download", summary="下载案件文档（解密，鉴权）")
def download_document(
    case_id: str,
    doc_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    _require_access(db, user, case_id, request, "DOC_DOWNLOAD")
    doc = db.get(CaseDocument, doc_id)
    if not doc or doc.case_id != case_id:
        raise DomainError("文档不存在", code="DOC_NOT_FOUND")
    minio_store.assert_object_key_tenant(doc.object_key, doc.tenant_id)
    data = minio_store.get_decrypted(doc.object_key)
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DOC_DOWNLOAD",
        resource_type="document",
        resource_id=doc.id,
        detail={"case_id": case_id, "filename": doc.filename},
    )
    db.commit()
    return Response(
        content=data,
        media_type=doc.content_type or "application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc.filename)}"},
    )
