"""R3-02 上传→OCR→结构化→入卷服务（UX-02 / DATA-03）

- 原件加密存 MinIO（沿用 minio_store.put_encrypted），CaseDocument 记录元数据
- PDF：优先提取内嵌文本层（pypdfium2）；无文本层页面渲染为图像后走 OCR 引擎
- 图片：直接走 OCR 引擎（低置信度显式 needs_review 标记，禁止静默丢弃）
- 入库 CaseDocument.ocr_text_sanitized 前统一脱敏（手机号/身份证/银行卡/邮箱）
- 结构化字段采用确定性规则抽取，避免涉密案卷文本外发 LLM
"""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

import pypdfium2 as pdfium
import structlog
from PIL import Image

from backend.app.audit.service import write_audit
from backend.app.core.utils import DomainError, gen_id
from backend.app.crypto.service import desensitize
from backend.app.db.session import get_session_sync
from backend.app.models import CaseDocument, EvidenceItem
from backend.app.ocr.engine import CONFIDENCE_THRESHOLD, recognize_image
from backend.app.storage import minio_store
from backend.app.tenant.context import tenant_context

logger = structlog.get_logger()

ALLOWED_SUFFIX = {".pdf", ".png", ".jpg", ".jpeg", ".bmp"}
MAX_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 50
MIN_EMBEDDED_TEXT_CHARS = 20

_MAGIC = {
    ".pdf": (b"%PDF-",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".bmp": (b"BM",),
}

EVIDENCE_STATUS_LABELS = {
    "pending": "排队中",
    "processing": "识别中",
    "completed": "已入卷",
    "needs_review": "已入卷（待人工核对置信度）",
    "failed": "入卷失败",
}

_CATEGORIES: list[tuple[str, tuple[str, ...]]] = [
    ("裁判文书", ("判决书", "裁定书", "调解书")),
    ("债权凭证", ("借条", "欠条", "借据", "还款")),
    ("票据凭证", ("发票", "收据", "转账", "回单", "票据")),
    ("电子数据", ("聊天记录", "微信", "邮件", "短信")),
    ("合同协议", ("合同", "协议", "契约", "甲方", "乙方")),
]

_DATE_RE = re.compile(r"20\d{2}\s*(?:年|[-/])\s*\d{1,2}\s*(?:月|[-/])\s*\d{1,2}\s*日?")
_AMOUNT_RE = re.compile(r"(?:人民币|￥|¥)?\s?\d{1,12}(?:,\d{3})*(?:\.\d{1,2})?\s?元")
_CASE_NO_RE = re.compile(r"[（(]\s*20\d{2}\s*[）)][^\s，。；、]{2,30}?号")
_PARTY_ROLE_RE = re.compile(r"^(甲方|乙方|原告|被告|申请人|被申请人|出借人|借款人|出租人|承租人)\s*[:：]")


def _dedupe(items: list[str], limit: int = 10) -> list[str]:
    return list(dict.fromkeys(x for x in items if x))[:limit]


def _compact_cjk_spaces(text: str) -> str:
    """去除 Windows OCR 等引擎在相邻汉字间插入的空格，仅用于关键词/要素匹配（不改动原文）"""
    return re.sub(r"(?<=[\u4e00-\u9fa5])[ \t]+(?=[\u4e00-\u9fa5])", "", text)


def infer_evidence_category(text: str, filename: str = "") -> str:
    hay = _compact_cjk_spaces(f"{filename}\n{text}")
    for label, keywords in _CATEGORIES:
        if any(k in hay for k in keywords):
            return label
    return "书证材料"


def structure_evidence_text(text: str, filename: str) -> dict:
    """确定性结构化：不调用外部 LLM，不将 OCR 正文中的当事人姓名写入未加密 JSON 列"""
    compact = _compact_cjk_spaces(text)
    lines = [line.strip() for line in compact.splitlines() if line.strip()]
    roles = []
    for line in lines:
        m = _PARTY_ROLE_RE.match(line)
        if m:
            roles.append(m.group(1))
    return {
        "category": infer_evidence_category(text, filename),
        "title_guess": Path(filename).stem[:80],
        "dates": _dedupe([re.sub(r"\s+", "", m.group(0)) for m in _DATE_RE.finditer(compact)]),
        "amounts": _dedupe([re.sub(r"\s+", "", m.group(0)) for m in _AMOUNT_RE.finditer(compact)]),
        "case_numbers": _dedupe([m.group(0) for m in _CASE_NO_RE.finditer(text)]),
        "party_roles_present": _dedupe(roles),
        "line_count": len(lines),
        "char_count": len(text.strip()),
    }


def validate_upload(filename: str, data: bytes) -> tuple[str, str]:
    """校验后缀、大小、魔数与图像完整性，返回 (清理后的文件名, 小写后缀)"""
    safe_name = Path(filename or "unnamed").name
    suffix = Path(safe_name).suffix.lower()
    if suffix not in ALLOWED_SUFFIX:
        raise DomainError(f"仅支持 PDF 或图片格式：{sorted(ALLOWED_SUFFIX)}", code="EVIDENCE_FILE_TYPE_INVALID")
    if not data:
        raise DomainError("上传文件为空", code="EVIDENCE_FILE_EMPTY")
    if len(data) > MAX_BYTES:
        raise DomainError("文件超过 20MB 限制", code="EVIDENCE_FILE_TOO_LARGE")
    if not any(data.startswith(m) for m in _MAGIC[suffix]):
        raise DomainError("文件内容与扩展名不匹配或文件已损坏", code="EVIDENCE_MAGIC_INVALID")
    if suffix != ".pdf":
        try:
            img = Image.open(BytesIO(data))
            img.verify()
        except Exception:
            raise DomainError("图片文件损坏或无法解码", code="EVIDENCE_IMAGE_INVALID") from None
    return safe_name, suffix


def _ocr_single_image(image_bytes: bytes, suffix: str) -> dict:
    tmp = Path(tempfile.gettempdir()) / f"zjl_ev_{gen_id()}{suffix}"
    tmp.write_bytes(image_bytes)
    try:
        result = recognize_image(str(tmp))
    finally:
        tmp.unlink(missing_ok=True)
    text = (result.get("text") or "").strip()
    if not text:
        err = result.get("error") or "未识别到有效文字"
        raise DomainError(f"OCR 识别失败：{str(err)[:150]}", code="OCR_EMPTY_OR_ERROR")
    return {
        "text": result.get("text") or "",
        "confidence": float(result.get("confidence") if result.get("confidence") is not None else 0.0),
        "needs_review": bool(result.get("needs_review", True)),
        "provider": str(result.get("provider") or "ocr"),
    }


def extract_pdf_or_image(
    data: bytes,
    filename: str,
    on_progress: Callable[[int], None] | None = None,
) -> dict:
    suffix = Path(filename).suffix.lower()
    texts: list[str] = []
    confs: list[float] = []
    weights: list[int] = []
    needs_review = False
    providers: set[str] = set()

    if suffix == ".pdf":
        try:
            pdf = pdfium.PdfDocument(data)
        except Exception:
            raise DomainError("PDF 无法解析或已损坏", code="EVIDENCE_PDF_INVALID") from None
        try:
            page_count = len(pdf)
            if page_count < 1:
                raise DomainError("PDF 无有效页面", code="EVIDENCE_PDF_EMPTY")
            if page_count > MAX_PDF_PAGES:
                raise DomainError(f"PDF 页数超过 {MAX_PDF_PAGES} 页上限", code="EVIDENCE_PDF_TOO_MANY_PAGES")
            for idx in range(page_count):
                page = pdf[idx]
                try:
                    embedded = (page.get_textpage().get_text_range() or "").strip()
                    if len(embedded) >= MIN_EMBEDDED_TEXT_CHARS:
                        texts.append(embedded)
                        confs.append(0.99)
                        weights.append(max(len(embedded), 1))
                        providers.add("pdf_text")
                    else:
                        # 扫描页：渲染成图像后走跨平台 OCR
                        pil_img = page.render(scale=2).to_pil()
                        buf = BytesIO()
                        pil_img.save(buf, format="PNG")
                        r = _ocr_single_image(buf.getvalue(), ".png")
                        texts.append(r["text"])
                        confs.append(r["confidence"])
                        weights.append(max(len(r["text"].strip()), 1))
                        needs_review = needs_review or r["needs_review"]
                        providers.add(r["provider"])
                finally:
                    page.close()
                if on_progress:
                    on_progress(10 + int(80 * (idx + 1) / page_count))
        finally:
            pdf.close()
        full_text = "\n\n".join(texts).strip()
        if not full_text:
            raise DomainError("OCR 未识别到有效文字，请检查扫描件清晰度", code="OCR_EMPTY_OR_ERROR")
        ocr_provider = "pdf_text" if providers == {"pdf_text"} else "+".join(sorted(providers))
    else:
        r = _ocr_single_image(data, suffix)
        full_text = r["text"].strip()
        confs = [r["confidence"]]
        weights = [max(len(full_text), 1)]
        needs_review = r["needs_review"]
        page_count = 1
        ocr_provider = r["provider"]
        if on_progress:
            on_progress(90)

    overall_conf = round(sum(c * w for c, w in zip(confs, weights, strict=True)) / max(sum(weights), 1), 3)
    needs_review = needs_review or overall_conf < CONFIDENCE_THRESHOLD
    structured = structure_evidence_text(full_text, filename)
    return {
        "text": full_text,
        "sanitized_text": desensitize(full_text) or "",
        "confidence": overall_conf,
        "needs_review": needs_review,
        "provider": ocr_provider[:64],
        "page_count": page_count,
        "structured": structured,
    }


def run_evidence_pipeline(evidence_id: str, trace_id: str = "") -> dict:
    """执行入卷流水线（Celery 任务或同步/降级内联调用）；失败落库 failed 供人工重试"""
    db = get_session_sync()
    tid = trace_id or gen_id("trc_")
    ev_tid = "default"
    try:
        ev_probe = db.get(EvidenceItem, evidence_id, execution_options={"skip_tenant_filter": True})
        if not ev_probe:
            return {"evidence_id": evidence_id, "status": "not_found"}
        ev_tid = ev_probe.tenant_id or "default"
    except Exception:  # noqa: BLE001
        db.rollback()
    db.close()

    db = get_session_sync()
    try:
        with tenant_context(ev_tid):
            return _run_evidence_in_tenant(db, evidence_id, tid)
    finally:
        db.close()


def _run_evidence_in_tenant(db, evidence_id: str, tid: str) -> dict:
    try:
        ev = db.get(EvidenceItem, evidence_id)
        if not ev:
            return {"evidence_id": evidence_id, "status": "not_found"}
        doc = db.get(CaseDocument, ev.document_id)
        if not doc:
            raise DomainError("关联文档记录不存在", code="DOC_NOT_FOUND")
        ev.status = "processing"
        ev.progress = 10
        ev.attempts = (ev.attempts or 0) + 1
        ev.error_message = None
        ev.needs_review = False
        db.commit()

        def _on_progress(pct: int) -> None:
            ev.progress = max(ev.progress, min(pct, 99))
            db.commit()

        from backend.app.storage.minio_store import assert_object_key_tenant

        assert_object_key_tenant(doc.object_key, ev.tenant_id)
        data = minio_store.get_decrypted(doc.object_key)
        result = extract_pdf_or_image(data, doc.filename, on_progress=_on_progress)

        doc.ocr_text_sanitized = result["sanitized_text"]
        if not doc.summary:
            doc.summary = result["structured"]["category"]
        ev.status = "needs_review" if result["needs_review"] else "completed"
        ev.progress = 100
        ev.confidence = result["confidence"]
        ev.needs_review = result["needs_review"]
        ev.structured_json = json.dumps(result["structured"], ensure_ascii=False)
        ev.page_count = result["page_count"]
        ev.ocr_provider = result["provider"]
        ev.error_message = None
        write_audit(
            db,
            trace_id=tid,
            actor_id=ev.created_by,
            action="EVIDENCE_INGESTED",
            resource_type="evidence_item",
            resource_id=ev.id,
            detail={
                "case_id": ev.case_id,
                "document_id": doc.id,
                "status": ev.status,
                "confidence": ev.confidence,
                "needs_review": ev.needs_review,
                "page_count": ev.page_count,
                "attempts": ev.attempts,
            },
        )
        db.commit()
        return {"evidence_id": ev.id, "status": ev.status, "progress": 100, "confidence": ev.confidence}
    except Exception as exc:  # noqa: BLE001 失败统一落库供前端重试
        db.rollback()
        message = exc.message if isinstance(exc, DomainError) else "识别或入卷失败，请重试"
        if not isinstance(exc, DomainError):
            logger.error("evidence_pipeline_error", evidence_id=evidence_id, error=str(exc)[:300])
        try:
            ev = db.get(EvidenceItem, evidence_id)
            if ev:
                ev.status = "failed"
                ev.error_message = str(message)[:300]
                ev.needs_review = False
                write_audit(
                    db,
                    trace_id=tid,
                    actor_id=ev.created_by,
                    action="EVIDENCE_INGEST_FAILED",
                    resource_type="evidence_item",
                    resource_id=ev.id,
                    result="error",
                    detail={"case_id": ev.case_id, "error": ev.error_message, "attempts": ev.attempts},
                )
                db.commit()
        except Exception:  # noqa: BLE001 二次落库失败不覆盖原异常语义
            db.rollback()
            logger.error("evidence_failure_record_failed", evidence_id=evidence_id)
        return {"evidence_id": evidence_id, "status": "failed"}


def _broker_reachable() -> bool:
    """快速 TCP 探测 broker（0.5s 超时），避免 Celery/kombu 默认重试阻塞 HTTP 请求数十秒"""
    import socket
    from urllib.parse import urlsplit

    from backend.app.core.config import get_settings

    parsed = urlsplit(get_settings().redis_url)
    if not parsed.hostname:
        return False
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 6379), timeout=0.5):
            return True
    except OSError:
        return False


def dispatch_evidence_pipeline(evidence_id: str, *, sync: bool = False, trace_id: str = "") -> str:
    """默认投递 Celery 队列；显式 sync 或队列不可用时内联执行，保证小文件/本地开发可用"""
    if sync:
        run_evidence_pipeline(evidence_id, trace_id)
        return "sync"
    if not _broker_reachable():
        logger.warning("evidence_broker_unreachable_inline", evidence_id=evidence_id)
        run_evidence_pipeline(evidence_id, trace_id)
        return "inline_fallback"
    try:
        from worker.tasks import process_evidence_ingest

        process_evidence_ingest.apply_async(args=[evidence_id, trace_id], retry=False)
        return "celery"
    except Exception as exc:  # noqa: BLE001 队列不可用时内联降级，避免任务永久卡 pending
        logger.warning("evidence_celery_fallback_inline", evidence_id=evidence_id, reason=str(exc)[:150])
        run_evidence_pipeline(evidence_id, trace_id)
        return "inline_fallback"
