"""文书工作台 API（R3-01 UX-01 / DATA-02）

覆盖：改稿（乐观锁）→ 批注 → AI 建议逐条采纳/拒绝 → 版本 diff → 终审绑定版本哈希 → 带 AI 标识导出。
所有端点强制行级案件访问校验（can_access_case），终审额外要求 case:approve 与二次确认。
"""

from __future__ import annotations

import difflib
import hashlib
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import ensure_lawyer_approved, require_perms
from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError, PermissionDeniedError, utcnow
from backend.app.db.session import get_db
from backend.app.models import (
    Case,
    DocumentAnnotation,
    DocumentSuggestion,
    DocumentVersion,
    DocumentWorkspace,
    User,
)
from backend.app.rbac.service import can_access_case

router = APIRouter(prefix="/doc-workbench", tags=["文书工作台"])

AI_DISCLAIMER = "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _get_case_or_404(db: Session, case_id: str) -> Case:
    case = db.get(Case, case_id)
    if not case:
        raise DomainError("案件不存在", code="CASE_NOT_FOUND")
    return case


def _check_access(db: Session, user: User, case_id: str, *, write: bool = False) -> None:
    if not can_access_case(db, user, case_id, write=write):
        raise PermissionDeniedError("无权访问该案件（行级数据权限拦截）")


def _get_ws(db: Session, user: User, ws_id: str, *, write: bool = False) -> DocumentWorkspace:
    ws = db.get(DocumentWorkspace, ws_id)
    if not ws:
        raise DomainError("文书工作稿不存在", code="WORKSPACE_NOT_FOUND")
    _check_access(db, user, ws.case_id, write=write)
    return ws


def _snapshot(db: Session, ws: DocumentWorkspace, *, user_id: str, note: str | None = None) -> DocumentVersion:
    ver = DocumentVersion(
        workspace_id=ws.id,
        version=ws.version,
        content=ws.content,
        content_sha256=ws.content_sha256,
        note=note,
        created_by=user_id,
    )
    db.add(ver)
    db.flush()
    return ver


def _clear_final_if_draft_changed(ws: DocumentWorkspace) -> None:
    """已终审稿件内容再修订 → 当前稿回到 draft（须重新终审）；保留历史终审版本哈希供溯源"""
    if ws.status == "finalized":
        ws.status = "draft"


def _ws_view(db: Session, ws: DocumentWorkspace) -> dict:
    open_annotations = (
        db.execute(
            select(func.count(DocumentAnnotation.id)).where(
                DocumentAnnotation.workspace_id == ws.id, DocumentAnnotation.status == "open"
            )
        ).scalar()
        or 0
    )
    pending_suggestions = (
        db.execute(
            select(func.count(DocumentSuggestion.id)).where(
                DocumentSuggestion.workspace_id == ws.id, DocumentSuggestion.status == "pending"
            )
        ).scalar()
        or 0
    )
    final_valid = bool(
        ws.status == "finalized" and ws.final_content_sha256 and ws.content_sha256 == ws.final_content_sha256
    )
    return {
        "id": ws.id,
        "case_id": ws.case_id,
        "title": ws.title,
        "doc_type": ws.doc_type,
        "content": ws.content,
        "version": ws.version,
        "content_sha256": ws.content_sha256,
        "status": ws.status,
        "final_version_id": ws.final_version_id,
        "final_content_sha256": ws.final_content_sha256,
        "final_binding_valid": final_valid,
        "finalized_by": ws.finalized_by,
        "finalized_at": ws.finalized_at.isoformat() if ws.finalized_at else None,
        "open_annotations": open_annotations,
        "pending_suggestions": pending_suggestions,
        "updated_at": ws.updated_at.isoformat() if ws.updated_at else None,
        "created_at": ws.created_at.isoformat() if ws.created_at else None,
    }


def _check_base_version(ws: DocumentWorkspace, base_version: int | None) -> None:
    if base_version is not None and base_version != ws.version:
        raise DomainError(
            f"版本冲突：工作稿当前为 v{ws.version}，提交基于 v{base_version}，请刷新后重试",
            code="VERSION_CONFLICT",
        )


def _annotation_view(a: DocumentAnnotation) -> dict:
    return {
        "id": a.id,
        "workspace_id": a.workspace_id,
        "version": a.version,
        "quote": a.quote,
        "body": a.body,
        "status": a.status,
        "author_id": a.author_id,
        "resolved_by": a.resolved_by,
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


def _suggestion_view(s: DocumentSuggestion) -> dict:
    return {
        "id": s.id,
        "workspace_id": s.workspace_id,
        "base_version": s.base_version,
        "anchor_text": s.anchor_text,
        "suggestion_text": s.suggestion_text,
        "reason": s.reason,
        "source": s.source,
        "status": s.status,
        "decided_by": s.decided_by,
        "decided_at": s.decided_at.isoformat() if s.decided_at else None,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


# ================= 工作稿 CRUD 与乐观锁 =================


class WorkspaceCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    doc_type: str = Field("indictment", max_length=32)
    content: str = ""
    from_case_draft: bool = Field(False, description="content 为空时自动取案件最新 DraftAgent 草稿")


@router.post("/cases/{case_id}/workspaces", summary="新建文书工作稿")
def create_workspace(
    case_id: str,
    body: WorkspaceCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    _check_access(db, user, case_id, write=True)
    _get_case_or_404(db, case_id)
    content = body.content
    if not content and body.from_case_draft:
        from backend.app.api.v1.workbench import _latest_agent_result

        draft = _latest_agent_result(db, case_id, "DraftAgent") or {}
        content = draft.get("content") or ""
    sha = _sha256(content)
    ws = DocumentWorkspace(
        case_id=case_id,
        title=body.title.strip(),
        doc_type=body.doc_type,
        content=content,
        version=1,
        status="draft",
        content_sha256=sha,
        created_by=user.id,
    )
    db.add(ws)
    db.flush()
    _snapshot(db, ws, user_id=user.id, note="初始版本")
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DOC_WS_CREATE",
        resource_type="document_workspace",
        resource_id=ws.id,
        detail={"case_id": case_id, "version": 1, "content_sha256": sha},
    )
    db.commit()
    db.refresh(ws)
    return _ws_view(db, ws)


@router.get("/cases/{case_id}/workspaces", summary="案件文书工作稿列表")
def list_workspaces(
    case_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    _get_case_or_404(db, case_id)
    _check_access(db, user, case_id)
    rows = (
        db.execute(
            select(DocumentWorkspace)
            .where(DocumentWorkspace.case_id == case_id)
            .order_by(DocumentWorkspace.updated_at.desc())
        )
        .scalars()
        .all()
    )
    return {"items": [_ws_view(db, w) for w in rows]}


@router.get("/workspaces/{ws_id}", summary="工作稿详情")
def get_workspace(
    ws_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    return _ws_view(db, _get_ws(db, user, ws_id))


class WorkspaceUpdateRequest(BaseModel):
    content: str
    base_version: int = Field(..., ge=1)
    note: str | None = Field(None, max_length=255)


@router.put("/workspaces/{ws_id}", summary="保存改稿（乐观锁；终审后修改自动使终审哈希失效）")
def update_workspace(
    ws_id: str,
    body: WorkspaceUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    ws = _get_ws(db, user, ws_id, write=True)
    _check_base_version(ws, body.base_version)
    if body.content == ws.content:
        return _ws_view(db, ws)
    ws.content = body.content
    ws.content_sha256 = _sha256(body.content)
    ws.version += 1
    _clear_final_if_draft_changed(ws)
    ver = _snapshot(db, ws, user_id=user.id, note=body.note or "在线编辑")
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DOC_WS_EDIT",
        resource_type="document_workspace",
        resource_id=ws.id,
        detail={"version": ws.version, "content_sha256": ws.content_sha256},
    )
    db.commit()
    db.refresh(ws)
    view = _ws_view(db, ws)
    view["version_id"] = ver.id
    return view


# ================= 版本与 diff =================


@router.get("/workspaces/{ws_id}/versions", summary="历史版本列表")
def list_versions(
    ws_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    _get_ws(db, user, ws_id)
    rows = (
        db.execute(
            select(DocumentVersion)
            .where(DocumentVersion.workspace_id == ws_id)
            .order_by(DocumentVersion.version.desc())
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": v.id,
                "version": v.version,
                "content_sha256": v.content_sha256,
                "note": v.note,
                "created_by": v.created_by,
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in rows
        ]
    }


def _get_version(db: Session, ws_id: str, version_num: int) -> DocumentVersion:
    v = db.execute(
        select(DocumentVersion).where(DocumentVersion.workspace_id == ws_id, DocumentVersion.version == version_num)
    ).scalar_one_or_none()
    if not v:
        raise DomainError(f"版本 v{version_num} 不存在", code="VERSION_NOT_FOUND")
    return v


@router.get("/workspaces/{ws_id}/versions/{version_num}", summary="查看指定版本正文")
def get_version(
    ws_id: str,
    version_num: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    _get_ws(db, user, ws_id)
    v = _get_version(db, ws_id, version_num)
    return {
        "version": v.version,
        "content": v.content,
        "content_sha256": v.content_sha256,
        "note": v.note,
        "created_at": v.created_at.isoformat() if v.created_at else None,
    }


@router.get("/workspaces/{ws_id}/diff", summary="版本对比（unified diff + 结构化行）")
def diff_versions(
    ws_id: str,
    from_version: int = Query(..., ge=1),
    to_version: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    ws = _get_ws(db, user, ws_id)
    v_from = _get_version(db, ws_id, from_version)
    target_num = to_version or ws.version
    v_to = _get_version(db, ws_id, target_num)
    diff_lines = list(
        difflib.unified_diff(
            v_from.content.splitlines(),
            v_to.content.splitlines(),
            fromfile=f"v{v_from.version}",
            tofile=f"v{v_to.version}",
            lineterm="",
        )
    )
    added = removed = 0
    structured: list[dict[str, str]] = []
    for line in diff_lines:
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
            structured.append({"op": "add", "text": line[1:]})
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
            structured.append({"op": "del", "text": line[1:]})
        elif line.startswith(" ") or line.startswith("@@"):
            structured.append(
                {
                    "op": "meta" if line.startswith("@@") else "context",
                    "text": line.lstrip(" ") if not line.startswith("@@") else line,
                }
            )
    return {
        "from_version": v_from.version,
        "to_version": v_to.version,
        "added": added,
        "removed": removed,
        "unified": "\n".join(diff_lines),
        "lines": structured,
    }


# ================= 批注 =================


class AnnotationCreateRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=2000)
    quote: str | None = Field(None, max_length=512)
    base_version: int | None = None


@router.post("/workspaces/{ws_id}/annotations", summary="新增批注（可锚定原文片段）")
def create_annotation(
    ws_id: str,
    body: AnnotationCreateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    ws = _get_ws(db, user, ws_id, write=True)
    _check_base_version(ws, body.base_version)
    quote_text = body.quote.strip() if body.quote and body.quote.strip() else None
    if quote_text and quote_text not in ws.content:
        raise DomainError("批注锚定的原文片段在当前稿中不存在", code="ANCHOR_NOT_FOUND")
    a = DocumentAnnotation(
        workspace_id=ws.id,
        version=ws.version,
        quote=quote_text,
        body=body.body.strip(),
        status="open",
        author_id=user.id,
    )
    db.add(a)
    db.commit()
    db.refresh(a)
    return _annotation_view(a)


@router.get("/workspaces/{ws_id}/annotations", summary="批注列表")
def list_annotations(
    ws_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    _get_ws(db, user, ws_id)
    rows = (
        db.execute(
            select(DocumentAnnotation)
            .where(DocumentAnnotation.workspace_id == ws_id)
            .order_by(DocumentAnnotation.created_at.asc())
        )
        .scalars()
        .all()
    )
    return {"items": [_annotation_view(a) for a in rows]}


class AnnotationStatusRequest(BaseModel):
    status: str = Field(..., pattern="^(open|resolved)$")


@router.post("/annotations/{annotation_id}/status", summary="标记批注已解决/重开")
def set_annotation_status(
    annotation_id: str,
    body: AnnotationStatusRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    a = db.get(DocumentAnnotation, annotation_id)
    if not a:
        raise DomainError("批注不存在", code="ANNOTATION_NOT_FOUND")
    _get_ws(db, user, a.workspace_id, write=True)
    a.status = body.status
    a.resolved_by = user.id if body.status == "resolved" else None
    a.resolved_at = utcnow() if body.status == "resolved" else None
    db.commit()
    db.refresh(a)
    return _annotation_view(a)


# ================= AI 建议采纳/拒绝 =================


class SuggestionCreateRequest(BaseModel):
    anchor_text: str = Field(..., min_length=1, max_length=512)
    suggestion_text: str = Field(..., min_length=1)
    reason: str | None = Field(None, max_length=1000)
    source: str = Field("ai", pattern="^(ai|rule|manual)$")


@router.post("/workspaces/{ws_id}/suggestions", summary="登记一条 AI/规则修改建议")
def create_suggestion(
    ws_id: str,
    body: SuggestionCreateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    ws = _get_ws(db, user, ws_id, write=True)
    s = DocumentSuggestion(
        workspace_id=ws.id,
        base_version=ws.version,
        anchor_text=body.anchor_text,
        suggestion_text=body.suggestion_text,
        reason=body.reason,
        source=body.source,
        status="pending",
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return _suggestion_view(s)


@router.get("/workspaces/{ws_id}/suggestions", summary="建议列表")
def list_suggestions(
    ws_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    _get_ws(db, user, ws_id)
    rows = (
        db.execute(
            select(DocumentSuggestion)
            .where(DocumentSuggestion.workspace_id == ws_id)
            .order_by(DocumentSuggestion.created_at.asc())
        )
        .scalars()
        .all()
    )
    return {"items": [_suggestion_view(s) for s in rows]}


class SuggestionDecisionRequest(BaseModel):
    decision: str = Field(..., pattern="^(accepted|rejected)$")
    base_version: int = Field(..., ge=1)


@router.post("/suggestions/{suggestion_id}/decision", summary="逐条采纳/拒绝建议（采纳写新版本快照并乐观锁校验）")
def decide_suggestion(
    suggestion_id: str,
    body: SuggestionDecisionRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:write")),
):
    s = db.get(DocumentSuggestion, suggestion_id)
    if not s:
        raise DomainError("建议不存在", code="SUGGESTION_NOT_FOUND")
    ws = _get_ws(db, user, s.workspace_id, write=True)
    if s.status != "pending":
        if s.status == body.decision:
            return {**_suggestion_view(s), "version": ws.version, "content": ws.content}
        raise DomainError("该建议已处理为其他状态，不可重复变更", code="SUGGESTION_ALREADY_DECIDED")
    _check_base_version(ws, body.base_version)

    if body.decision == "accepted":
        if s.anchor_text not in ws.content:
            raise DomainError("建议锚点原文已不在当前稿中，无法安全采纳", code="ANCHOR_STALE")
        ws.content = ws.content.replace(s.anchor_text, s.suggestion_text, 1)
        ws.content_sha256 = _sha256(ws.content)
        ws.version += 1
        _clear_final_if_draft_changed(ws)
        _snapshot(db, ws, user_id=user.id, note=f"采纳建议 {s.id[:12]}")
    s.status = body.decision
    s.decided_by = user.id
    s.decided_at = utcnow()
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DOC_SUGGESTION_DECIDE",
        resource_type="document_workspace",
        resource_id=ws.id,
        detail={"suggestion_id": s.id, "decision": body.decision, "version": ws.version},
    )
    db.commit()
    db.refresh(s)
    return {**_suggestion_view(s), "version": ws.version, "content": ws.content}


# ================= 终审绑定版本哈希 + 导出 =================


class FinalizeRequest(BaseModel):
    base_version: int = Field(..., ge=1)
    confirm: bool = Field(False, description="二次确认（SPEC SEC-01 终审敏感操作必须二次确认）")
    comments: str = Field("", max_length=500)


@router.post("/workspaces/{ws_id}/finalize", summary="律师终审：绑定当前版本内容哈希并锁定终审稿")
def finalize_workspace(
    ws_id: str,
    body: FinalizeRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:approve")),
):
    ensure_lawyer_approved(user)
    ws = _get_ws(db, user, ws_id)
    if not body.confirm:
        raise DomainError("终审为敏感操作，必须显式二次确认（confirm=true）", code="CONFIRM_REQUIRED")
    _check_base_version(ws, body.base_version)

    final_ver = _get_version(db, ws.id, ws.version)
    ws.status = "finalized"
    ws.final_version_id = final_ver.id
    ws.final_content_sha256 = ws.content_sha256
    ws.finalized_by = user.id
    ws.finalized_at = utcnow()
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DOC_WS_FINALIZE",
        resource_type="document_workspace",
        resource_id=ws.id,
        detail={
            "version": ws.version,
            "content_sha256": ws.content_sha256,
            "version_id": final_ver.id,
            "comments": body.comments,
        },
    )
    db.commit()
    db.refresh(ws)

    try:
        from backend.app.notify.service import notify_case_event

        notify_case_event(
            ws.case_id,
            type="task_completed",
            title=f"文书《{ws.title}》已完成终审（v{ws.version}）",
            body=f"终审绑定哈希 {ws.content_sha256[:16]}…",
            link_url=f"/doc-workbench?case_id={ws.case_id}&ws_id={ws.id}",
            dedup_key=f"doc_finalized:{ws.id}:{ws.version}",
        )
    except Exception:  # noqa: BLE001, S110 通知失败不影响已提交终审
        pass

    return _ws_view(db, ws)


@router.get("/workspaces/{ws_id}/export", summary="导出文书（带显式 AI 标识、版本哈希与终审绑定校验）")
def export_workspace(
    ws_id: str,
    request: Request,
    version_num: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("case:read")),
):
    ws = _get_ws(db, user, ws_id)
    target_version = version_num or ws.version
    v = _get_version(db, ws.id, target_version)
    if version_num is not None:
        # 显式导出指定历史版本：与该历史版本对应的终审哈希比对
        final_valid = bool(ws.final_content_sha256 and ws.final_content_sha256 == v.content_sha256)
    else:
        final_valid = bool(
            ws.status == "finalized" and ws.final_content_sha256 and ws.final_content_sha256 == v.content_sha256
        )
    header = (
        f"{AI_DISCLAIMER}\n"
        f"文书标题：{ws.title}\n"
        f"版本：v{v.version} | 内容SHA-256：{v.content_sha256} | "
        f"终审哈希绑定：{'有效（与律师终审版本一致）' if final_valid else '未终审/非终审版本'}\n\n"
    )
    content_bytes = (header + v.content).encode("utf-8")
    write_audit(
        db,
        trace_id=request.state.trace_id,
        actor_id=user.id,
        action="DOC_WS_EXPORT",
        resource_type="document_workspace",
        resource_id=ws.id,
        detail={"version": v.version, "content_sha256": v.content_sha256, "final_binding_valid": final_valid},
    )
    db.commit()
    filename = f"{ws.title}_v{v.version}.txt"
    return Response(
        content=content_bytes,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "X-Document-Version": str(v.version),
            "X-Content-Sha256": v.content_sha256,
            "X-Final-Binding-Valid": "true" if final_valid else "false",
        },
    )
