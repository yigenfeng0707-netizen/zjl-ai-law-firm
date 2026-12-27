"""OCR API（跨平台：Linux Tesseract / Windows 原生 OCR；低置信度人工提示）"""

from __future__ import annotations

import base64
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel

from backend.app.api.v1.deps import require_perms
from backend.app.core.utils import DomainError, gen_id
from backend.app.models import User
from backend.app.ocr.engine import recognize_image

router = APIRouter(tags=["OCR"])

ALLOWED_SUFFIX = {".png", ".jpg", ".jpeg", ".bmp"}


@router.post("/ocr/recognize", summary="图片文字识别（上传图片文件）")
async def recognize(file: UploadFile = File(...),
                    user: User = Depends(require_perms("ocr:read"))):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_SUFFIX:
        raise DomainError(f"仅支持图片格式：{sorted(ALLOWED_SUFFIX)}")
    data = await file.read()
    if len(data) > 10 * 1024 * 1024:
        raise DomainError("文件超过 10MB 限制")
    tmp = Path(tempfile.gettempdir()) / f"zjl_ocr_{gen_id()}{suffix}"
    tmp.write_bytes(data)
    try:
        result = recognize_image(str(tmp))
    finally:
        tmp.unlink(missing_ok=True)
    result["file_name"] = file.filename
    return result


class OcrB64Request(BaseModel):
    image_b64: str
    file_name: str = "image.png"


@router.post("/ocr/recognize-b64", summary="图片文字识别（base64）")
def recognize_b64(body: OcrB64Request,
                  user: User = Depends(require_perms("ocr:read"))):
    suffix = Path(body.file_name).suffix.lower()
    if suffix not in ALLOWED_SUFFIX:
        raise DomainError(f"仅支持图片格式：{sorted(ALLOWED_SUFFIX)}")
    try:
        data = base64.b64decode(body.image_b64, validate=True)
    except Exception:
        raise DomainError("图片 base64 无效")
    if len(data) > 10 * 1024 * 1024:
        raise DomainError("文件超过 10MB 限制")
    tmp = Path(tempfile.gettempdir()) / f"zjl_ocr_{gen_id()}{suffix}"
    tmp.write_bytes(data)
    try:
        result = recognize_image(str(tmp))
    finally:
        tmp.unlink(missing_ok=True)
    result["file_name"] = body.file_name
    return result
