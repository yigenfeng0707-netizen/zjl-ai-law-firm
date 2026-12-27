"""跨平台 OCR 引擎适配层（SPEC DATA-03）

优先级：
1. Tesseract CLI（Linux 生产容器：Dockerfile 已安装 tesseract-ocr + chi_sim 语言包）
2. Windows.Media.Ocr（Windows 本机开发：离线、私有）
3. 均不可用 → 显式 DomainError（禁止静默返回空结果）

返回统一结构：{text, language, confidence, needs_review, provider}
"""

from __future__ import annotations

import csv
import io
import os
import shutil
import subprocess
from pathlib import Path

from backend.app.core.utils import DomainError

CONFIDENCE_THRESHOLD = 0.75


def _tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def tesseract_ocr(image_path: str) -> dict:
    """调用 tesseract CLI 输出 TSV，解析文本与平均置信度（中文为主，OCR_LANG 可覆盖）"""
    lang = os.getenv("OCR_LANG", "chi_sim")
    try:
        out = subprocess.run(  # noqa: S603 固定参数列表，无 shell
            ["tesseract", image_path, "stdout", "-l", lang, "--psm", "6", "tsv"],  # noqa: S607
            capture_output=True,
            timeout=120,
        )
    except Exception as e:  # noqa: BLE001
        return {"text": "", "error": f"tesseract 调用失败: {e}", "needs_review": True, "provider": "tesseract"}
    if out.returncode != 0:
        err = (out.stderr or b"").decode("utf-8", errors="replace")[-300:]
        return {"text": "", "error": err, "needs_review": True, "provider": "tesseract"}
    raw = (out.stdout or b"").decode("utf-8", errors="replace")
    rows = list(csv.reader(io.StringIO(raw), delimiter="\t"))
    if not rows:
        return {"text": "", "language": lang, "confidence": 0.0, "needs_review": True, "provider": "tesseract"}
    header, body = rows[0], rows[1:]
    idx = {name: i for i, name in enumerate(header)}
    lines: dict[tuple[str, str, str], list[str]] = {}
    confs: list[float] = []
    for r in body:
        if len(r) < len(header):
            continue
        try:
            conf = float(r[idx["conf"]])
        except (ValueError, KeyError):
            continue
        if conf < 0:  # 非文字行
            continue
        text = r[idx["text"]].strip()
        if not text:
            continue
        confs.append(conf)
        key = (r[idx["page_num"]], r[idx["block_num"]], r[idx["par_num"]], r[idx["line_num"]])
        lines.setdefault(key, []).append(text)
    text = "\n".join("".join(ws) for _, ws in sorted(lines.items()))
    confidence = round((sum(confs) / len(confs)) / 100.0, 3) if confs else 0.0
    return {
        "text": text,
        "language": lang,
        "confidence": confidence,
        "needs_review": (not text.strip()) or confidence < CONFIDENCE_THRESHOLD,
        "provider": "tesseract",
    }


def recognize_image(image_path: str) -> dict:
    """统一 OCR 入口：Tesseract 优先，Windows OCR 兜底，不可用显式失败"""
    if not Path(image_path).exists():
        raise DomainError("待识别图片不存在", code="OCR_FILE_NOT_FOUND")
    if _tesseract_available():
        return tesseract_ocr(image_path)
    if shutil.which("powershell"):
        from backend.app.ocr.windows_ocr import windows_ocr

        return windows_ocr(image_path)
    raise DomainError(
        "OCR 引擎不可用：未安装 tesseract（Linux）且无 PowerShell（Windows）",
        code="OCR_ENGINE_UNAVAILABLE",
    )
