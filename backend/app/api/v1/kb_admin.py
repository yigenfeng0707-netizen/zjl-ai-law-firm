"""知识运营后台接口（T-16 / SPEC KB-02）

- 角色/权限：`kb:read` / `kb:write` / `kb:review` / `kb:publish`（admin 编辑，managing_partner 复核；编辑与复核不得同一人）
- 状态机：draft → pending_review → published → deprecated；复核驳回退回 draft
- 审计：每次变更写 `kb_change_logs` + 哈希链 `audit_logs`
- 模板版本：复核通过时版本递增并留存完整快照，支持回滚到任意历史版本
- 向量一致性：仅 published 实体生成/更新 `kb_chunks`；失效时同步将 chunk 标为 repealed
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import get_db, require_perms
from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError, PermissionDeniedError, utcnow
from backend.app.knowledge.rag import KnowledgeRAG
from backend.app.models import (
    DocTemplate,
    KbChangeLog,
    LawArticle,
    LawVersion,
    Precedent,
    RiskRule,
    User,
)

router = APIRouter(prefix="/admin/kb", tags=["知识运营"])

ENTITY_MODELS = {
    "law": LawArticle,
    "precedent": Precedent,
    "template": DocTemplate,
    "rule": RiskRule,
}
REQUIRED_FIELDS = {
    "law": ("law_name", "article_no", "content"),
    "precedent": ("case_no", "title", "court", "summary"),
    "template": ("code", "name", "doc_type", "body"),
    "rule": ("code", "name", "rule_type", "pattern", "severity", "suggestion"),
}
UNIQUE_FIELDS = {
    "law": ("law_name", "article_no"),
    "precedent": ("case_no",),
    "template": ("code",),
    "rule": ("code",),
}
AUDIT_PREFIX = {
    "law": "KB_LAW",
    "precedent": "KB_PRECEDENT",
    "template": "KB_TEMPLATE",
    "rule": "KB_RULE",
}
CHUNK_TEXT = {
    "law": lambda e: f"《{e.law_name}》{e.article_no}：{e.content}",
    "precedent": lambda e: f"【{e.case_no}】{e.title}：{e.summary}",
    "rule": lambda e: f"【{e.name}】{e.pattern} → {e.suggestion}",
}
CHUNK_SOURCE_TYPE = {"law": "law", "precedent": "precedent", "rule": "risk_rule"}
VALIDITY_CN = {"现行有效": "effective", "废止或失效": "repealed", "已被修改": "amended", "尚未施行": "pending"}
ALLOWED_TRANSITIONS = {
    "draft": {"pending_review"},
    "pending_review": {"published", "draft"},
    "published": {"deprecated"},
    "deprecated": set(),
}
SNAPSHOT_FIELDS = {
    "law": ("law_name", "article_no", "content", "validity", "version", "source", "source_url", "effective_date"),
    "precedent": ("case_no", "title", "court", "summary", "holding", "validity", "source_url", "case_type"),
    "template": ("code", "name", "doc_type", "body", "required_fields", "version", "change_note"),
    "rule": ("code", "name", "rule_type", "pattern", "severity", "suggestion", "law_ref", "enabled", "version"),
}


class SelfReviewError(PermissionDeniedError):
    """双人复核强校验：编辑人与复核人不得为同一人"""

    def __init__(self):
        super().__init__("编辑人与复核人不得为同一人（双人复核）")
        self.code = "SELF_REVIEW_FORBIDDEN"


class ReviewAction(BaseModel):
    action: str  # approve / reject
    reason: str = ""


class TemplatePublish(BaseModel):
    version: str = ""
    change_note: str = ""


class TemplateRollback(BaseModel):
    target_version: str


class ImportPayload(BaseModel):
    entity_type: str
    items: list[dict[str, Any]]
    dry_run: bool = False


class ReindexPayload(BaseModel):
    entity_type: str = "all"
    limit: int = 100


class PkulawSearchPayload(BaseModel):
    fulltext: str
    page_size: int = 5
    timeliness: list[str] | None = None
    title: str = ""


class LawVersionPayload(BaseModel):
    law_name: str
    law_code: str = ""
    version_label: str
    publish_date: str | None = None
    effective_date: str | None = None
    validity: str = "effective"
    is_current: bool = False
    source_url: str = ""
    pkulaw_doc_id: str = ""
    raw_sha256: str = ""


# ================= 公共辅助 =================


def _entity_type_or_404(entity_type: str):
    if entity_type not in ENTITY_MODELS:
        raise DomainError(f"不支持的知识实体类型：{entity_type}", code="INVALID_ENTITY_TYPE")
    return ENTITY_MODELS[entity_type]


def _get_entity(db: Session, entity_type: str, entity_id: str):
    model = _entity_type_or_404(entity_type)
    obj = db.get(model, entity_id)
    if obj is None:
        raise DomainError("知识条目不存在", code="KB_NOT_FOUND")
    return obj


def _set_updated_by(obj, user_id: str) -> None:
    if hasattr(obj, "updated_by"):
        obj.updated_by = user_id


def _status(obj) -> str:
    return getattr(obj, "status", None) or "published"


def _snapshot(entity_type: str, obj) -> dict[str, Any]:
    out = {}
    for f in SNAPSHOT_FIELDS[entity_type]:
        v = getattr(obj, f, None)
        out[f] = v.isoformat() if isinstance(v, datetime) else v
    return out


def _diff(before: dict | None, after: dict | None) -> str:
    return json.dumps({"before": before, "after": after}, ensure_ascii=False, default=str)


def _log_change(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    action: str,
    trace_id: str,
    operator_id: str | None = None,
    reviewer_id: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
) -> KbChangeLog:
    entry = KbChangeLog(
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        diff_json=_diff(before, after),
        operator_id=operator_id,
        reviewer_id=reviewer_id,
        trace_id=trace_id,
        created_at=utcnow(),
    )
    db.add(entry)
    return entry


def _write_audit(
    db: Session,
    request: Request,
    user: User,
    action: str,
    entity_type: str,
    entity_id: str,
    detail: dict,
) -> None:
    write_audit(
        db,
        trace_id=getattr(request.state, "trace_id", ""),
        actor_id=user.id,
        actor_role="kb_operator",
        action=action,
        resource_type=f"kb_{entity_type}",
        resource_id=entity_id,
        ip=request.client.host if request.client else None,
        detail=detail,
    )


def _validate_payload(entity_type: str, body: dict) -> dict:
    missing = [f for f in REQUIRED_FIELDS[entity_type] if not str(body.get(f) or "").strip()]
    if missing:
        raise DomainError(f"缺少必填字段：{', '.join(missing)}", code="KB_REQUIRED_FIELDS")
    clean = dict(body)
    if entity_type == "law":
        raw_validity = str(clean.get("validity") or "effective")
        clean["validity"] = VALIDITY_CN.get(raw_validity, raw_validity)
        clean.setdefault("law_code", clean["law_name"])
        if clean["validity"] not in ("effective", "repealed", "amended", "unknown", "pending"):
            raise DomainError(f"非法时效状态：{clean['validity']}", code="INVALID_VALIDITY")
    if entity_type in ("law", "precedent", "template", "rule"):
        clean.setdefault("status", "draft")
    return clean


def _find_existing(db: Session, entity_type: str, clean: dict):
    model = ENTITY_MODELS[entity_type]
    stmt = select(model)
    for key in UNIQUE_FIELDS[entity_type]:
        stmt = stmt.where(getattr(model, key) == clean[key])
    return db.execute(stmt).scalar_one_or_none()


def _apply_fields(obj, entity_type: str, clean: dict) -> None:
    allowed = set(SNAPSHOT_FIELDS[entity_type]) | {
        "law_code",
        "source",
        "version",
        "source_url",
        "fetched_at",
        "raw_sha256",
        "repealed_by",
        "repeal_date",
        "holding",
        "trial_level",
        "keywords",
        "enabled",
        "change_note",
    }
    for k, v in clean.items():
        if k in allowed and hasattr(obj, k):
            if k in ("publish_date", "effective_date", "repeal_date", "fetched_at"):
                if v in (None, ""):
                    v = None
                elif isinstance(v, str):
                    v = datetime.fromisoformat(v.replace("Z", "+00:00"))
            elif k in ("required_fields", "keywords") and isinstance(v, (list, dict)):
                v = json.dumps(v, ensure_ascii=False)
            elif k == "law_code" and isinstance(v, str):
                v = v[:64] or str(clean.get("law_name") or "")[:64]
            setattr(obj, k, v)


def _upsert_chunk_for(db: Session, entity_type: str, obj, validity: str | None = None) -> None:
    if entity_type not in CHUNK_TEXT:
        return
    rag = KnowledgeRAG(db)
    rag.upsert_chunk(
        source_type=CHUNK_SOURCE_TYPE[entity_type],
        source_id=obj.id,
        chunk_text=CHUNK_TEXT[entity_type](obj),
        validity=validity or getattr(obj, "validity", "effective") or "effective",
    )


def _mark_chunk_repealed(db: Session, entity_type: str, entity_id: str) -> None:
    from sqlalchemy import text as sa_text

    db.execute(
        sa_text("UPDATE kb_chunks SET validity='repealed' WHERE source_type=:st AND source_id=:sid"),
        {"st": CHUNK_SOURCE_TYPE.get(entity_type, entity_type), "sid": entity_id},
    )


def _transition(obj, target: str) -> None:
    current = _status(obj)
    if target not in ALLOWED_TRANSITIONS.get(current, set()):
        raise DomainError(f"非法状态迁移：{current} → {target}", code="KB_INVALID_TRANSITION")


def _assert_not_self_review(obj, user: User) -> None:
    owner = getattr(obj, "updated_by", None) or getattr(obj, "created_by", None)
    if owner and owner == user.id:
        raise SelfReviewError()


def _next_version(current: str | None) -> str:
    try:
        major, minor = (current or "1.0").split(".", 1)
        return f"{major}.{int(minor) + 1}"
    except (ValueError, AttributeError):
        return "1.1"


# ================= 通用业务动作 =================


def _create_draft(
    db: Session, entity_type: str, body: dict, user: User, trace_id: str, *, skip_audit: bool = False
) -> Any:
    clean = _validate_payload(entity_type, body)
    existing = _find_existing(db, entity_type, clean)
    # 已发布条目允许发起新修订草稿（版本链留痕）；草稿/待复核态禁止重复创建
    if existing is not None and _status(existing) not in ("deprecated", "published"):
        raise DomainError("知识条目已存在草稿或待复核版本，请勿重复创建", code="KB_ENTITY_EXISTS")
    revision = existing is not None and _status(existing) == "published"
    obj = existing
    before = _snapshot(entity_type, obj) if obj is not None else None
    if obj is None:
        obj = ENTITY_MODELS[entity_type]()
    _apply_fields(obj, entity_type, clean)
    obj.status = "draft"
    if hasattr(obj, "created_by"):
        obj.created_by = getattr(obj, "created_by", None) or user.id
    _set_updated_by(obj, user.id)
    obj.updated_at = utcnow()
    obj.reviewed_by = None
    obj.reviewed_at = None
    db.add(obj)
    db.flush()
    _log_change(
        db,
        entity_type=entity_type,
        entity_id=obj.id,
        action=f"{AUDIT_PREFIX[entity_type]}_{'REVISION' if revision else 'CREATE'}",
        trace_id=trace_id,
        operator_id=user.id,
        before=before,
        after=_snapshot(entity_type, obj),
    )
    if not skip_audit:
        _write_audit(
            db,
            _dummy_request(trace_id),
            user,
            f"{AUDIT_PREFIX[entity_type]}_{'REVISION' if revision else 'CREATE'}",
            entity_type,
            obj.id,
            {"after": _snapshot(entity_type, obj)},
        )
    return obj


class _DummyState:
    def __init__(self, trace_id: str):
        self.trace_id = trace_id


def _dummy_request(trace_id: str):
    from types import SimpleNamespace

    return SimpleNamespace(state=_DummyState(trace_id), client=None)


def _submit(db: Session, entity_type: str, obj, user: User, trace_id: str) -> None:
    _transition(obj, "pending_review")
    before = _snapshot(entity_type, obj)
    obj.status = "pending_review"
    _set_updated_by(obj, user.id)
    obj.updated_at = utcnow()
    _log_change(
        db,
        entity_type=entity_type,
        entity_id=obj.id,
        action=f"{AUDIT_PREFIX[entity_type]}_SUBMIT",
        trace_id=trace_id,
        operator_id=user.id,
        before=before,
        after=_snapshot(entity_type, obj),
    )
    _write_audit(
        db,
        _dummy_request(trace_id),
        user,
        f"{AUDIT_PREFIX[entity_type]}_SUBMIT",
        entity_type,
        obj.id,
        {"status": "pending_review"},
    )


def _review(
    db: Session, entity_type: str, obj, action: str, user: User, trace_id: str, reason: str = "", version: str = ""
) -> dict:
    if action not in ("approve", "reject"):
        raise DomainError("复核动作仅支持 approve / reject", code="INVALID_ACTION")
    if action == "approve" and _status(obj) == "pending_review":
        _assert_not_self_review(obj, user)
    target = "published" if action == "approve" else "draft"
    _transition(obj, target)
    before = _snapshot(entity_type, obj)
    obj.status = target
    obj.reviewed_by = user.id
    obj.reviewed_at = utcnow()
    obj.updated_at = utcnow()
    if entity_type == "template" and action == "approve":
        obj.version = version or _next_version(obj.version)
        obj.published_at = utcnow()
    db.flush()
    if action == "approve":
        _upsert_chunk_for(db, entity_type, obj)
    _log_change(
        db,
        entity_type=entity_type,
        entity_id=obj.id,
        action=f"{AUDIT_PREFIX[entity_type]}_{'APPROVE' if action == 'approve' else 'REJECT'}",
        trace_id=trace_id,
        reviewer_id=user.id,
        before=before,
        after=_snapshot(entity_type, obj),
    )
    _write_audit(
        db,
        _dummy_request(trace_id),
        user,
        f"{AUDIT_PREFIX[entity_type]}_{'APPROVE' if action == 'approve' else 'REJECT'}",
        entity_type,
        obj.id,
        {"reason": reason, "before": before, "after": _snapshot(entity_type, obj)},
    )
    return {"id": obj.id, "status": obj.status, "version": getattr(obj, "version", None)}


def _repeal(db: Session, entity_type: str, obj, user: User, trace_id: str, repealed_by: str = "") -> None:
    _transition(obj, "deprecated")
    _assert_not_self_review(obj, user)
    before = _snapshot(entity_type, obj)
    obj.status = "deprecated"
    obj.reviewed_by = user.id
    obj.reviewed_at = utcnow()
    obj.updated_at = utcnow()
    if entity_type in ("law", "precedent"):
        obj.validity = "repealed"
    if hasattr(obj, "enabled"):
        obj.enabled = False
    if entity_type == "law":
        obj.repeal_date = utcnow()
        if repealed_by:
            obj.repealed_by = repealed_by
    _mark_chunk_repealed(db, entity_type, obj.id)
    _log_change(
        db,
        entity_type=entity_type,
        entity_id=obj.id,
        action=f"{AUDIT_PREFIX[entity_type]}_REPEAL",
        trace_id=trace_id,
        reviewer_id=user.id,
        before=before,
        after=_snapshot(entity_type, obj),
    )
    _write_audit(
        db,
        _dummy_request(trace_id),
        user,
        f"{AUDIT_PREFIX[entity_type]}_REPEAL",
        entity_type,
        obj.id,
        {"repealed_by": repealed_by},
    )


def _list_items(
    db: Session, entity_type: str, status: str = "", q: str = "", page: int = 1, page_size: int = 20
) -> dict:
    model = ENTITY_MODELS[entity_type]
    stmt = select(model)
    if status and status != "all":
        stmt = stmt.where(model.status == status)
    if q:
        search_field = {"law": "law_name", "precedent": "title", "template": "name", "rule": "name"}[entity_type]
        stmt = stmt.where(or_(getattr(model, search_field).contains(q), model.id.contains(q)))
    total = len(db.execute(stmt).scalars().all())
    items = (
        db.execute(stmt.order_by(model.created_at.desc()).offset((page - 1) * page_size).limit(page_size))
        .scalars()
        .all()
    )
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [
            {"id": o.id, "status": _status(o), "version": getattr(o, "version", None), **_snapshot(entity_type, o)}
            for o in items
        ],
    }


# ================= CRUD / 状态机端点 =================

# ---- 法规 ----


@router.get("/laws", summary="法规列表（含草稿/发布/失效筛选）")
def list_laws(
    request: Request,
    status: str = "all",
    q: str = "",
    law_code: str = "",
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    _: User = Depends(require_perms("kb:read")),
):
    res = _list_items(db, "law", status, q, page, page_size)
    if law_code:
        res["items"] = [i for i in res["items"] if i.get("law_code") == law_code]
    return res


@router.post("/laws", summary="新增法规条文草稿")
def create_law(
    request: Request,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:write")),
):
    obj = _create_draft(db, "law", body, user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": obj.id, "status": obj.status}


@router.put("/laws/{entity_id}", summary="编辑法规草稿")
def update_law(
    entity_id: str,
    request: Request,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:write")),
):
    obj = _get_entity(db, "law", entity_id)
    if _status(obj) not in ("draft", "pending_review"):
        raise DomainError("仅草稿态可编辑；已发布条目请先失效或新建修订草稿", code="PUBLISHED_IMMUTABLE")
    clean = _validate_payload("law", body)
    before = _snapshot("law", obj)
    _apply_fields(obj, "law", clean)
    _set_updated_by(obj, user.id)
    obj.updated_at = utcnow()
    _log_change(
        db,
        entity_type="law",
        entity_id=obj.id,
        action="KB_LAW_UPDATE",
        trace_id=getattr(request.state, "trace_id", ""),
        operator_id=user.id,
        before=before,
        after=_snapshot("law", obj),
    )
    _write_audit(db, request, user, "KB_LAW_UPDATE", "law", obj.id, {"before": before, "after": _snapshot("law", obj)})
    db.commit()
    return {"id": obj.id, "status": obj.status}


@router.post("/laws/{entity_id}/submit", summary="法规草稿提交复核")
def submit_law(
    entity_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_perms("kb:write"))
):
    _submit(db, "law", _get_entity(db, "law", entity_id), user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": entity_id, "status": "pending_review"}


@router.post("/laws/{entity_id}/review", summary="法规复核（通过/驳回）")
def review_law(
    entity_id: str,
    body: ReviewAction,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:review")),
):
    res = _review(
        db,
        "law",
        _get_entity(db, "law", entity_id),
        body.action,
        user,
        getattr(request.state, "trace_id", ""),
        body.reason,
    )
    db.commit()
    return res


@router.post("/laws/{entity_id}/repeal", summary="法规失效（硬过滤立即生效）")
def repeal_law(
    entity_id: str,
    request: Request,
    repealed_by: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:review")),
):
    _repeal(db, "law", _get_entity(db, "law", entity_id), user, getattr(request.state, "trace_id", ""), repealed_by)
    db.commit()
    return {"id": entity_id, "status": "deprecated", "validity": "repealed"}


@router.get("/laws/{entity_id}/versions", summary="法规版本链")
def list_law_versions(entity_id: str, db: Session = Depends(get_db), _: User = Depends(require_perms("kb:read"))):
    law = _get_entity(db, "law", entity_id)
    rows = (
        db.execute(
            select(LawVersion)
            .where(LawVersion.law_code == (law.law_code or law.law_name))
            .order_by(LawVersion.effective_date.desc())
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": r.id,
                "version_label": r.version_label,
                "validity": r.validity,
                "is_current": r.is_current,
                "effective_date": r.effective_date.isoformat() if r.effective_date else None,
                "source_url": r.source_url,
            }
            for r in rows
        ]
    }


@router.post("/laws/{entity_id}/versions", summary="导入法规版本链")
def add_law_version(
    entity_id: str,
    body: LawVersionPayload,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:review")),
):
    law = _get_entity(db, "law", entity_id)
    code = body.law_code or law.law_code or law.law_name
    exists = db.execute(
        select(LawVersion).where(LawVersion.law_code == code, LawVersion.version_label == body.version_label)
    ).scalar_one_or_none()
    if exists is None:
        row = LawVersion(
            law_name=body.law_name,
            law_code=code,
            version_label=body.version_label,
            publish_date=datetime.fromisoformat(body.publish_date) if body.publish_date else None,
            effective_date=datetime.fromisoformat(body.effective_date) if body.effective_date else None,
            validity=body.validity,
            is_current=body.is_current,
            source_url=body.source_url,
            pkulaw_doc_id=body.pkulaw_doc_id,
            raw_sha256=body.raw_sha256,
            fetched_at=utcnow(),
        )
        db.add(row)
        _log_change(
            db,
            entity_type="law",
            entity_id=entity_id,
            action="KB_LAW_VERSION_IMPORT",
            trace_id=getattr(request.state, "trace_id", ""),
            reviewer_id=user.id,
            after=body.model_dump(),
        )
        _write_audit(db, request, user, "KB_LAW_VERSION_IMPORT", "law", entity_id, body.model_dump())
    db.commit()
    return {"law_code": code, "version_label": body.version_label}


# ---- 判例 / 风险规则（通用端点） ----


@router.get("/precedents", summary="判例列表")
def list_precedents(
    request: Request,
    status: str = "all",
    q: str = "",
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    _: User = Depends(require_perms("kb:read")),
):
    return _list_items(db, "precedent", status, q, page, page_size)


@router.post("/precedents", summary="新增判例草稿")
def create_precedent(
    request: Request,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:write")),
):
    obj = _create_draft(db, "precedent", body, user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": obj.id, "status": obj.status}


@router.put("/precedents/{entity_id}", summary="编辑判例草稿")
def update_precedent(
    entity_id: str,
    request: Request,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:write")),
):
    obj = _get_entity(db, "precedent", entity_id)
    if _status(obj) not in ("draft", "pending_review"):
        raise DomainError("仅草稿态可编辑", code="PUBLISHED_IMMUTABLE")
    clean = _validate_payload("precedent", body)
    before = _snapshot("precedent", obj)
    _apply_fields(obj, "precedent", clean)
    _set_updated_by(obj, user.id)
    obj.updated_at = utcnow()
    _log_change(
        db,
        entity_type="precedent",
        entity_id=obj.id,
        action="KB_PRECEDENT_UPDATE",
        trace_id=getattr(request.state, "trace_id", ""),
        operator_id=user.id,
        before=before,
        after=_snapshot("precedent", obj),
    )
    _write_audit(
        db,
        request,
        user,
        "KB_PRECEDENT_UPDATE",
        "precedent",
        obj.id,
        {"before": before, "after": _snapshot("precedent", obj)},
    )
    db.commit()
    return {"id": obj.id, "status": obj.status}


@router.post("/precedents/{entity_id}/submit", summary="判例提交复核")
def submit_precedent(
    entity_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_perms("kb:write"))
):
    _submit(db, "precedent", _get_entity(db, "precedent", entity_id), user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": entity_id, "status": "pending_review"}


@router.post("/precedents/{entity_id}/review", summary="判例复核")
def review_precedent(
    entity_id: str,
    body: ReviewAction,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:review")),
):
    res = _review(
        db,
        "precedent",
        _get_entity(db, "precedent", entity_id),
        body.action,
        user,
        getattr(request.state, "trace_id", ""),
        body.reason,
    )
    db.commit()
    return res


@router.post("/precedents/{entity_id}/repeal", summary="判例失效")
def repeal_precedent(
    entity_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_perms("kb:review"))
):
    _repeal(db, "precedent", _get_entity(db, "precedent", entity_id), user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": entity_id, "status": "deprecated"}


@router.get("/rules", summary="风险规则列表")
def list_rules(
    request: Request,
    status: str = "all",
    q: str = "",
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    _: User = Depends(require_perms("kb:read")),
):
    return _list_items(db, "rule", status, q, page, page_size)


@router.post("/rules", summary="新增风险规则草稿")
def create_rule(
    request: Request,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:write")),
):
    obj = _create_draft(db, "rule", body, user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": obj.id, "status": obj.status}


@router.put("/rules/{entity_id}", summary="编辑风险规则草稿")
def update_rule(
    entity_id: str,
    request: Request,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:write")),
):
    obj = _get_entity(db, "rule", entity_id)
    if _status(obj) not in ("draft", "pending_review"):
        raise DomainError("仅草稿态可编辑", code="PUBLISHED_IMMUTABLE")
    clean = _validate_payload("rule", body)
    before = _snapshot("rule", obj)
    _apply_fields(obj, "rule", clean)
    _set_updated_by(obj, user.id)
    obj.updated_at = utcnow()
    _log_change(
        db,
        entity_type="rule",
        entity_id=obj.id,
        action="KB_RULE_UPDATE",
        trace_id=getattr(request.state, "trace_id", ""),
        operator_id=user.id,
        before=before,
        after=_snapshot("rule", obj),
    )
    _write_audit(
        db, request, user, "KB_RULE_UPDATE", "rule", obj.id, {"before": before, "after": _snapshot("rule", obj)}
    )
    db.commit()
    return {"id": obj.id, "status": obj.status}


@router.post("/rules/{entity_id}/submit", summary="风险规则提交复核")
def submit_rule(
    entity_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_perms("kb:write"))
):
    _submit(db, "rule", _get_entity(db, "rule", entity_id), user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": entity_id, "status": "pending_review"}


@router.post("/rules/{entity_id}/review", summary="风险规则复核")
def review_rule(
    entity_id: str,
    body: ReviewAction,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:review")),
):
    res = _review(
        db,
        "rule",
        _get_entity(db, "rule", entity_id),
        body.action,
        user,
        getattr(request.state, "trace_id", ""),
        body.reason,
    )
    db.commit()
    return res


@router.post("/rules/{entity_id}/repeal", summary="风险规则下线（同时禁用 enabled）")
def repeal_rule(
    entity_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_perms("kb:review"))
):
    _repeal(db, "rule", _get_entity(db, "rule", entity_id), user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": entity_id, "status": "deprecated", "enabled": False}


# ---- 模板（版本发布与回滚） ----


@router.get("/templates", summary="模板列表")
def list_templates(
    request: Request,
    status: str = "all",
    q: str = "",
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    _: User = Depends(require_perms("kb:read")),
):
    return _list_items(db, "template", status, q, page, page_size)


@router.post("/templates", summary="新增模板草稿")
def create_template(
    request: Request,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:write")),
):
    obj = _create_draft(db, "template", body, user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": obj.id, "status": obj.status}


@router.put("/templates/{entity_id}", summary="编辑模板草稿")
def update_template(
    entity_id: str,
    request: Request,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:write")),
):
    obj = _get_entity(db, "template", entity_id)
    if _status(obj) not in ("draft", "pending_review"):
        raise DomainError("仅草稿态可编辑", code="PUBLISHED_IMMUTABLE")
    clean = _validate_payload("template", body)
    before = _snapshot("template", obj)
    _apply_fields(obj, "template", clean)
    _set_updated_by(obj, user.id)
    obj.updated_at = utcnow()
    _log_change(
        db,
        entity_type="template",
        entity_id=obj.id,
        action="KB_TEMPLATE_UPDATE",
        trace_id=getattr(request.state, "trace_id", ""),
        operator_id=user.id,
        before=before,
        after=_snapshot("template", obj),
    )
    _write_audit(
        db,
        request,
        user,
        "KB_TEMPLATE_UPDATE",
        "template",
        obj.id,
        {"before": before, "after": _snapshot("template", obj)},
    )
    db.commit()
    return {"id": obj.id, "status": obj.status}


@router.post("/templates/{entity_id}/submit", summary="模板提交复核")
def submit_template(
    entity_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_perms("kb:write"))
):
    _submit(db, "template", _get_entity(db, "template", entity_id), user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": entity_id, "status": "pending_review"}


@router.post("/templates/{entity_id}/review", summary="模板复核（通过即发布新版本）")
def review_template(
    entity_id: str,
    body: ReviewAction,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:review")),
):
    res = _review(
        db,
        "template",
        _get_entity(db, "template", entity_id),
        body.action,
        user,
        getattr(request.state, "trace_id", ""),
        body.reason,
    )
    db.commit()
    return res


@router.post("/templates/{entity_id}/repeal", summary="模板停用")
def repeal_template(
    entity_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_perms("kb:review"))
):
    _repeal(db, "template", _get_entity(db, "template", entity_id), user, getattr(request.state, "trace_id", ""))
    db.commit()
    return {"id": entity_id, "status": "deprecated"}


@router.post("/templates/{entity_id}/publish", summary="模板发布新版本（双人复核）")
def publish_template(
    entity_id: str,
    body: TemplatePublish,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:publish")),
):
    obj = _get_entity(db, "template", entity_id)
    if body.change_note:
        obj.change_note = body.change_note
    res = _review(db, "template", obj, "approve", user, getattr(request.state, "trace_id", ""), version=body.version)
    db.commit()
    return res


PUBLISHED_TEMPLATE_ACTIONS = ["KB_TEMPLATE_APPROVE", "KB_TEMPLATE_PUBLISH", "KB_TEMPLATE_ROLLBACK"]


@router.get("/templates/{entity_id}/versions", summary="模板版本历史（含快照）")
def template_versions(entity_id: str, db: Session = Depends(get_db), _: User = Depends(require_perms("kb:read"))):
    rows = (
        db.execute(
            select(KbChangeLog)
            .where(
                KbChangeLog.entity_type == "template",
                KbChangeLog.entity_id == entity_id,
                KbChangeLog.action.in_(PUBLISHED_TEMPLATE_ACTIONS),
            )
            .order_by(KbChangeLog.created_at.desc())
        )
        .scalars()
        .all()
    )
    out = []
    for r in rows:
        try:
            diff = json.loads(r.diff_json or "{}")
        except ValueError:
            diff = {}
        after = diff.get("after") or {}
        if after.get("version"):
            out.append(
                {
                    "log_id": r.id,
                    "version": after["version"],
                    "action": r.action,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "snapshot": after,
                }
            )
    return {"items": out}


@router.post("/templates/{entity_id}/rollback", summary="模板回滚到历史版本（生成新版本，保留审计）")
def rollback_template(
    entity_id: str,
    body: TemplateRollback,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:publish")),
):
    obj = _get_entity(db, "template", entity_id)
    _assert_not_self_review(obj, user)
    rows = (
        db.execute(
            select(KbChangeLog)
            .where(
                KbChangeLog.entity_type == "template",
                KbChangeLog.entity_id == entity_id,
                KbChangeLog.action.in_(PUBLISHED_TEMPLATE_ACTIONS),
            )
            .order_by(KbChangeLog.created_at.desc())
        )
        .scalars()
        .all()
    )
    target = None
    for r in rows:
        try:
            diff = json.loads(r.diff_json or "{}")
        except ValueError:
            continue
        # 仅认可已发布动作的 after 快照，避免草稿修订正文污染历史版本
        snap = diff.get("after") or {}
        if snap.get("version") == body.target_version and snap.get("body"):
            target = (r, snap)
            break
    if target is None:
        raise DomainError(f"未找到模板历史版本：{body.target_version}", code="KB_VERSION_NOT_FOUND")
    log_row, snap = target
    before = _snapshot("template", obj)
    for key in ("name", "doc_type", "body", "required_fields"):
        if key in snap and snap[key] is not None:
            setattr(obj, key, snap[key])
    obj.version = _next_version(obj.version)
    obj.prev_version_id = log_row.id
    obj.change_note = f"回滚至 {body.target_version}"
    obj.status = "published"
    obj.published_at = utcnow()
    obj.reviewed_by = user.id
    obj.reviewed_at = utcnow()
    obj.updated_at = utcnow()
    _log_change(
        db,
        entity_type="template",
        entity_id=obj.id,
        action="KB_TEMPLATE_ROLLBACK",
        trace_id=getattr(request.state, "trace_id", ""),
        reviewer_id=user.id,
        before=before,
        after=_snapshot("template", obj),
    )
    _write_audit(
        db,
        request,
        user,
        "KB_TEMPLATE_ROLLBACK",
        "template",
        obj.id,
        {"target_version": body.target_version, "before": before, "after": _snapshot("template", obj)},
    )
    db.commit()
    return {"id": obj.id, "version": obj.version, "status": obj.status, "change_note": obj.change_note}


# ================= 批量导入 / 变更日志 / 向量重建 / 法宝探活 =================


@router.post("/import", summary="批量导入草稿（支持 dry_run 校验）")
def batch_import(
    body: ImportPayload,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:write")),
):
    _entity_type_or_404(body.entity_type)
    errors = []
    for i, item in enumerate(body.items):
        try:
            _validate_payload(body.entity_type, item)
        except DomainError as e:
            errors.append({"index": i, "error": e.message})
    if body.dry_run or errors:
        return {
            "entity_type": body.entity_type,
            "total": len(body.items),
            "errors": errors,
            "dry_run": body.dry_run,
            "imported": 0,
        }
    trace_id = getattr(request.state, "trace_id", "")
    created = 0
    for item in body.items:
        try:
            _create_draft(db, body.entity_type, item, user, trace_id, skip_audit=True)
            created += 1
        except DomainError as e:
            errors.append({"item": str(item)[:100], "error": e.message})
    _write_audit(
        db,
        request,
        user,
        "KB_IMPORT",
        body.entity_type,
        "",
        {"total": len(body.items), "imported": created, "errors": errors[:20]},
    )
    db.commit()
    return {"entity_type": body.entity_type, "total": len(body.items), "imported": created, "errors": errors}


@router.get("/changes", summary="知识变更日志")
def list_changes(
    request: Request,
    entity_type: str = "",
    entity_id: str = "",
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    _: User = Depends(require_perms("kb:read")),
):
    stmt = select(KbChangeLog)
    if entity_type:
        stmt = stmt.where(KbChangeLog.entity_type == entity_type)
    if entity_id:
        stmt = stmt.where(KbChangeLog.entity_id == entity_id)
    rows = (
        db.execute(stmt.order_by(KbChangeLog.created_at.desc()).offset((page - 1) * page_size).limit(page_size))
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": r.id,
                "entity_type": r.entity_type,
                "entity_id": r.entity_id,
                "action": r.action,
                "operator_id": r.operator_id,
                "reviewer_id": r.reviewer_id,
                "trace_id": r.trace_id,
                "diff_json": r.diff_json,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


@router.post("/reindex", summary="重建发布态知识向量块")
def reindex(
    body: ReindexPayload,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:publish")),
):
    types = list(CHUNK_TEXT) if body.entity_type == "all" else [body.entity_type]
    for t in types:
        if t not in CHUNK_TEXT:
            raise DomainError(f"不支持的向量化类型：{t}", code="INVALID_ENTITY_TYPE")
    count = 0
    for t in types:
        model = ENTITY_MODELS[t]
        rows = db.execute(select(model).where(model.status == "published").limit(body.limit)).scalars().all()
        for obj in rows:
            _upsert_chunk_for(db, t, obj)
            count += 1
    _write_audit(db, request, user, "KB_REINDEX", body.entity_type, "", {"count": count})
    db.commit()
    return {"reindexed": count}


@router.get("/pkulaw/status", summary="北大法宝连通性与积分状态（免费查询）")
def pkulaw_status(request: Request, db: Session = Depends(get_db), _: User = Depends(require_perms("kb:read"))):
    from backend.app.knowledge.pkulaw_client import get_pkulaw_client

    client = get_pkulaw_client()
    if not client.enabled:
        return {"enabled": False, "endpoint": client._url()}
    return {
        "enabled": True,
        "endpoint": client._url(),
        "balance": client.get_points_balance(),
        "tools": len(client.list_tools()),
    }


@router.post("/pkulaw/search", summary="北大法宝检索预览（结果仅展示，不自动入库）")
def pkulaw_search(
    body: PkulawSearchPayload,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_perms("kb:read")),
):
    from backend.app.knowledge.pkulaw_client import get_pkulaw_client

    client = get_pkulaw_client()
    text = client.search_law_articles_by_keyword(
        body.fulltext,
        page_size=body.page_size,
        timeliness=body.timeliness,
        title=body.title or None,
    )
    _write_audit(db, request, user, "KB_PKULAW_SEARCH", "pkulaw", "", {"fulltext": body.fulltext[:120]})
    db.commit()
    return {"text": text}
