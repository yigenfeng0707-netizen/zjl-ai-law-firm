"""电子签章 API（自动生成印章 + 盖章 + 验签留痕）"""

from __future__ import annotations

import base64
import hashlib
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.v1.deps import require_perms
from backend.app.core.utils import DomainError, gen_id
from backend.app.db.session import get_db
from backend.app.models import SealRecord, Tenant, User
from backend.app.ocr.seal import generate_seal, make_verification_record, stamp_seal
from backend.app.tenant.context import get_current_tenant_id
from backend.app.tenant.service import get_effective_config

router = APIRouter(tags=["电子签章"])


@router.post("/esign/seal/generate", summary="生成演示样章（PNG base64，非法律效力电子签章）")
def generate(user: User = Depends(require_perms("esign:seal")), db: Session = Depends(get_db)):
    eff = get_effective_config(db.get(Tenant, get_current_tenant_id()))
    org_name, seal_no = eff["seal_org_name"], eff["seal_no"]
    png_path = generate_seal(org_name, seal_no)
    b64 = base64.b64encode(Path(png_path).read_bytes()).decode()
    from backend.app.ocr.seal import _seal_id

    return {
        "seal_id": _seal_id(org_name, seal_no),
        "org_name": org_name,
        "seal_no": seal_no,
        "legal_effect": False,
        "seal_type": "demo_watermark",
        "note": "演示样章（PIL 本地生成），不具法律效力；正式签章须接入持牌电子签章服务商",
        "png_base64": b64,
    }


class SealRequest(BaseModel):
    document_name: str
    document_b64: str  # 文档图片 base64（PNG/JPG）


@router.post("/esign/seal/stamp", summary="演示样章盖章并留痕（非法律效力，CA 接入后替换）")
def stamp(body: SealRequest, user: User = Depends(require_perms("esign:seal")), db: Session = Depends(get_db)):
    eff = get_effective_config(db.get(Tenant, get_current_tenant_id()))
    org_name, seal_no = eff["seal_org_name"], eff["seal_no"]
    try:
        doc_bytes = base64.b64decode(body.document_b64, validate=True)
    except Exception:
        raise DomainError("文档 base64 无效") from None
    if len(doc_bytes) > 10 * 1024 * 1024:
        raise DomainError("文档超过 10MB 限制")
    tmp = Path(tempfile.gettempdir())
    doc_path = tmp / f"zjl_doc_{gen_id()}.png"
    doc_path.write_bytes(doc_bytes)
    seal_path = generate_seal(org_name, seal_no)
    stamped_path = tmp / f"zjl_stamped_{gen_id()}.png"
    stamp_seal(str(doc_path), seal_path, str(stamped_path))
    record = make_verification_record(str(stamped_path), org_name, seal_no, user.username)
    row = SealRecord(
        id=gen_id("seal_"),
        org_name=record["org_name"],
        seal_no=record["seal_no"],
        signer=record["signer"],
        file_sha256=record["file_sha256"],
        file_name=body.document_name,
        algorithm=record["algorithm"],
    )
    db.add(row)
    db.commit()
    return {
        "seal_record_id": row.id,
        "legal_effect": False,
        "seal_type": "demo_watermark",
        "verification": record,
        "stamped_b64": base64.b64encode(Path(stamped_path).read_bytes()).decode(),
    }


@router.get("/esign/records", summary="验签记录列表（可按文件哈希核验）")
def records(
    file_sha256: str | None = None, user: User = Depends(require_perms("esign:seal")), db: Session = Depends(get_db)
):
    stmt = select(SealRecord)
    if file_sha256:
        stmt = stmt.where(SealRecord.file_sha256 == file_sha256)
    rows = db.execute(stmt.order_by(SealRecord.created_at.desc()).limit(100)).scalars().all()
    return {
        "items": [
            {
                "id": r.id,
                "org_name": r.org_name,
                "seal_no": r.seal_no,
                "signer": r.signer,
                "file_sha256": r.file_sha256,
                "file_name": r.file_name,
                "algorithm": r.algorithm,
                "legal_effect": False,
                "seal_type": "demo_watermark",
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


class VerifyRequest(BaseModel):
    document_b64: str


@router.post("/esign/verify", summary="文件哈希核验（SHA256）")
def verify(body: VerifyRequest, user: User = Depends(require_perms("esign:seal")), db: Session = Depends(get_db)):
    try:
        doc_bytes = base64.b64decode(body.document_b64, validate=True)
    except Exception:
        raise DomainError("文档 base64 无效") from None
    h = hashlib.sha256(doc_bytes).hexdigest()
    matched = db.execute(select(SealRecord).where(SealRecord.file_sha256 == h)).scalars().all()
    return {
        "file_sha256": h,
        "sealed": bool(matched),
        "records": [
            {
                "id": r.id,
                "signer": r.signer,
                "seal_no": r.seal_no,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in matched
        ],
    }
