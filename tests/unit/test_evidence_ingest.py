"""R3-02 上传→OCR→结构化→入卷单元测试（图片/文本PDF/扫描PDF/低置信度/失败重试/越权下载403）"""

from __future__ import annotations

import io
import secrets

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

pytestmark = pytest.mark.unit

from backend.app.core.utils import DomainError  # noqa: E402
from backend.app.db.session import Base, engine, get_session_sync  # noqa: E402
from backend.app.main import create_app  # noqa: E402
from backend.app.models import Case, CaseMember, Client, Role, User, UserRole  # noqa: E402
from backend.app.storage import minio_store  # noqa: E402

OBJECTS: dict[str, bytes] = {}


class _NonceClient:
    def __init__(self, c):
        self._c = c

    def request(self, method, url, **kw):
        h = dict(kw.pop("headers", {}) or {})
        h["X-Request-Nonce"] = secrets.token_hex(12)
        return self._c.request(method, url, headers=h, **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)


@pytest.fixture(scope="module")
def client():
    Base.metadata.create_all(engine)
    from backend.app.rbac.service import seed_rbac

    db = get_session_sync()
    try:
        seed_rbac(db)
    finally:
        db.close()
    app = create_app()
    with TestClient(app, base_url="http://testserver") as c:
        yield _NonceClient(c)


@pytest.fixture(autouse=True)
def _fake_storage(monkeypatch):
    OBJECTS.clear()

    def _put(key: str, data: bytes, content_type: str = "application/octet-stream") -> int:
        OBJECTS[key] = data
        return len(data)

    def _get(key: str) -> bytes:
        if key not in OBJECTS:
            raise DomainError("对象不存在", code="STORAGE_UNAVAILABLE")
        return OBJECTS[key]

    monkeypatch.setattr(minio_store, "put_encrypted", _put)
    monkeypatch.setattr(minio_store, "get_decrypted", _get)


def _mk_user(client: TestClient, prefix: str, roles: list[str]) -> tuple[dict, str]:
    uname = f"{prefix}_{secrets.token_hex(3)}"
    r = client.post(
        "/api/v1/auth/register", json={"username": uname, "password": "Password123!", "email": f"{uname}@x.cn"}
    )
    assert r.status_code == 200, r.text
    tokens = r.json()
    db = get_session_sync()
    try:
        u = db.query(User).filter(User.username == uname).one()
        db.query(UserRole).where(UserRole.user_id == u.id).delete()
        for rc in roles:
            role = db.query(Role).filter(Role.code == rc).one()
            db.add(UserRole(user_id=u.id, role_id=role.id))
        u.review_status = "approved" if "lawyer" in roles else None
        db.commit()
        uid = u.id
    finally:
        db.close()
    return {"Authorization": f"Bearer {tokens['access_token']}"}, uid


def _mk_case(owner_id: str) -> tuple[str, str]:
    db = get_session_sync()
    try:
        c = Client(name_encrypted="enc", level="secret")
        db.add(c)
        db.flush()
        case = Case(case_no=f"ZJL-EV-{secrets.token_hex(4)}", title="证据入卷测试案件", client_id=c.id, level="secret")
        db.add(case)
        db.flush()
        db.add(
            CaseMember(
                case_id=case.id,
                user_id=owner_id,
                role_in_case="承办律师",
                can_read=True,
                can_write=True,
                can_approve=True,
            )
        )
        db.commit()
        return case.id, c.id
    finally:
        db.close()


def _make_png() -> bytes:
    img = Image.new("RGB", (400, 120), "white")
    ImageDraw.Draw(img).text((10, 40), "IOU Receipt", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_scanned_pdf() -> bytes:
    img = Image.new("RGB", (600, 200), "white")
    ImageDraw.Draw(img).text((20, 40), "Scanned Contract Page", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PDF")
    return buf.getvalue()


def _make_text_pdf(lines: list[str]) -> bytes:
    content = "BT /F1 14 Tf 50 750 Td 20 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(content.encode())} >>\nstream\n{content}\nendstream".encode(),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


class TestEvidenceIngest:
    def test_image_upload_ingest_structure_desensitize_and_download(self, client, monkeypatch):
        from backend.app.evidence import service as ev_svc

        monkeypatch.setattr(
            ev_svc,
            "recognize_image",
            lambda _p: {
                "text": "借条\n借款人：张三\n2026年05月01日 借款人民币50000元\n联系电话 13800138000",
                "confidence": 0.93,
                "needs_review": False,
                "provider": "fake_ocr",
            },
        )
        h, uid = _mk_user(client, "law", ["lawyer"])
        cid, _ = _mk_case(uid)
        png = _make_png()
        r = client.post(
            f"/api/v1/cases/{cid}/evidence/upload?sync=true",
            headers=h,
            files={"file": ("借条照片.png", png, "image/png")},
            data={"title": "借条原件照片"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "completed" and body["progress"] == 100
        assert body["confidence"] == 0.93 and body["needs_review"] is False
        assert "2026年05月01日" in body["structured"]["dates"]
        assert any("50000" in a for a in body["structured"]["amounts"])
        assert "13800138000" not in (body["ocr_preview"] or "")

        lst = client.get(f"/api/v1/cases/{cid}/evidence", headers=h)
        assert lst.status_code == 200 and len(lst.json()["items"]) == 1

        dl = client.get(f"/api/v1/cases/{cid}/documents/{body['document_id']}/download", headers=h)
        assert dl.status_code == 200 and dl.content == png

    def test_text_pdf_and_scanned_pdf_each_ingest_success(self, client, monkeypatch):
        from backend.app.evidence import service as ev_svc

        ocr_calls: list[str] = []

        def _fake_ocr(p):
            ocr_calls.append(p)
            return {
                "text": "扫描合同 甲方：某公司\n2026-06-01",
                "confidence": 0.88,
                "needs_review": False,
                "provider": "fake",
            }

        monkeypatch.setattr(ev_svc, "recognize_image", _fake_ocr)
        h, uid = _mk_user(client, "law", ["lawyer"])
        cid, _ = _mk_case(uid)

        text_pdf = _make_text_pdf(["Loan Agreement Amount 30000 yuan", "Date 2026-04-12"])
        r1 = client.post(
            f"/api/v1/cases/{cid}/evidence/upload?sync=true",
            headers=h,
            files={"file": ("loan_text.pdf", text_pdf, "application/pdf")},
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["status"] == "completed" and r1.json()["ocr_provider"] == "pdf_text"
        assert "2026-04-12" in r1.json()["structured"]["dates"]
        assert ocr_calls == [], "内嵌文本 PDF 不应走 OCR"

        r2 = client.post(
            f"/api/v1/cases/{cid}/evidence/upload?sync=true",
            headers=h,
            files={"file": ("scan_contract.pdf", _make_scanned_pdf(), "application/pdf")},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["status"] == "completed" and len(ocr_calls) == 1

    def test_low_confidence_flag_and_failure_retry(self, client, monkeypatch):
        from backend.app.evidence import service as ev_svc

        mode = {"state": "fail"}

        def _fake_ocr(_p):
            if mode["state"] == "fail":
                return {"text": "", "error": "tesseract timeout", "needs_review": True, "provider": "tesseract"}
            return {"text": "收据 金额1000元", "confidence": 0.45, "needs_review": True, "provider": "fake"}

        monkeypatch.setattr(ev_svc, "recognize_image", _fake_ocr)
        h, uid = _mk_user(client, "law", ["lawyer"])
        cid, _ = _mk_case(uid)

        r = client.post(
            f"/api/v1/cases/{cid}/evidence/upload?sync=true",
            headers=h,
            files={"file": ("receipt.png", _make_png(), "image/png")},
        )
        assert r.status_code == 200, r.text
        ev = r.json()
        assert ev["status"] == "failed" and ev["error_message"] and ev["attempts"] == 1

        r_still_fail = client.post(f"/api/v1/evidence/{ev['id']}/retry?sync=true", headers=h)
        assert r_still_fail.status_code == 200 and r_still_fail.json()["status"] == "failed"
        assert r_still_fail.json()["attempts"] == 2

        mode["state"] = "low_conf"
        r_ok = client.post(f"/api/v1/evidence/{ev['id']}/retry?sync=true", headers=h)
        assert r_ok.status_code == 200 and r_ok.json()["status"] == "needs_review"
        assert r_ok.json()["needs_review"] is True and r_ok.json()["progress"] == 100

        r_conflict = client.post(f"/api/v1/evidence/{ev['id']}/retry?sync=true", headers=h)
        assert r_conflict.status_code == 409

    def test_unauthorized_download_and_upload_403_and_file_validation(self, client, monkeypatch):
        from backend.app.evidence import service as ev_svc

        monkeypatch.setattr(
            ev_svc,
            "recognize_image",
            lambda _p: {"text": "合同文本", "confidence": 0.9, "needs_review": False, "provider": "fake"},
        )
        h_owner, uid_owner = _mk_user(client, "owner", ["lawyer"])
        h_other, _ = _mk_user(client, "other", ["lawyer"])
        h_client, _ = _mk_user(client, "cust", ["client"])
        cid, _ = _mk_case(uid_owner)

        r = client.post(
            f"/api/v1/cases/{cid}/evidence/upload?sync=true",
            headers=h_owner,
            files={"file": ("m.png", _make_png(), "image/png")},
        )
        assert r.status_code == 200
        ev = r.json()

        assert client.get(f"/api/v1/cases/{cid}/evidence", headers=h_other).status_code == 403
        assert client.get(f"/api/v1/evidence/{ev['id']}", headers=h_other).status_code == 403
        assert (
            client.post(
                f"/api/v1/cases/{cid}/evidence/upload",
                headers=h_other,
                files={"file": ("m.png", _make_png(), "image/png")},
            ).status_code
            == 403
        )
        # 越权下载原件必须 403（其他律师与未授权客户角色）
        dl_url = f"/api/v1/cases/{cid}/documents/{ev['document_id']}/download"
        assert client.get(dl_url, headers=h_other).status_code == 403
        assert client.get(dl_url, headers=h_client).status_code == 403

        r_fake_png = client.post(
            f"/api/v1/cases/{cid}/evidence/upload?sync=true",
            headers=h_owner,
            files={"file": ("fake.png", b"not a png", "image/png")},
        )
        assert r_fake_png.status_code == 400 and r_fake_png.json()["code"] == "EVIDENCE_MAGIC_INVALID"
        r_bad_ext = client.post(
            f"/api/v1/cases/{cid}/evidence/upload?sync=true",
            headers=h_owner,
            files={"file": ("a.exe", b"MZ123", "application/octet-stream")},
        )
        assert r_bad_ext.status_code == 400 and r_bad_ext.json()["code"] == "EVIDENCE_FILE_TYPE_INVALID"

    def test_structure_handles_windows_ocr_spacing(self):
        from backend.app.evidence.service import structure_evidence_text

        out = structure_evidence_text("借 条\n甲 方 ： 张 伟\n借 款 金 额 人 民 币 50000 元\n2026 年 05 月 01 日", "借条.png")
        assert out["category"] == "债权凭证"
        assert out["dates"] == ["2026年05月01日"]
        assert out["amounts"] == ["人民币50000元"]
        assert out["party_roles_present"] == ["甲方"]

    def test_celery_task_calls_pipeline(self, monkeypatch):
        from worker.tasks import process_evidence_ingest

        called = []

        def _run(eid, tid=""):
            called.append((eid, tid))
            return {"evidence_id": eid, "status": "completed"}

        monkeypatch.setattr("backend.app.evidence.service.run_evidence_pipeline", _run)
        out = process_evidence_ingest.run("evd_test_1", "trc_test")
        assert out["status"] == "completed" and called == [("evd_test_1", "trc_test")]

    def test_celery_broker_down_falls_back_inline(self, monkeypatch):
        from backend.app.evidence import service as ev_svc

        monkeypatch.setattr(ev_svc, "_broker_reachable", lambda: False)
        monkeypatch.setattr(
            ev_svc, "run_evidence_pipeline", lambda eid, tid="": {"evidence_id": eid, "status": "completed"}
        )
        assert ev_svc.dispatch_evidence_pipeline("evd_x") == "inline_fallback"

    def test_celery_broker_available_dispatches_task(self, monkeypatch):
        from backend.app.evidence import service as ev_svc
        from worker.tasks import process_evidence_ingest

        sent = []
        monkeypatch.setattr(ev_svc, "_broker_reachable", lambda: True)
        monkeypatch.setattr(process_evidence_ingest, "apply_async", lambda args, retry: sent.append((args, retry)))
        assert ev_svc.dispatch_evidence_pipeline("evd_y", trace_id="trc_1") == "celery"
        assert sent == [(["evd_y", "trc_1"], False)]


class TestEnsureBucketIdempotent:
    """回归：多请求并发初始化同一新桶时，409 BucketAlreadyOwnedByYou 不得误报为对象存储不可用"""

    @staticmethod
    def _s3err(code: str):
        from minio.error import S3Error

        return S3Error(None, code=code, message="m", resource="b", request_id="r", host_id="h")

    def test_already_owned_bucket_treated_as_success(self, monkeypatch):
        from backend.app.storage import minio_store

        class FakeMinio:
            def bucket_exists(self, name):
                return False

            def make_bucket(self, name):
                raise self._s3err("BucketAlreadyOwnedByYou")

            _s3err = staticmethod(self._s3err)

        monkeypatch.setattr(minio_store, "_client", lambda: FakeMinio())
        assert minio_store.ensure_bucket() == minio_store._bucket()

    def test_other_s3_errors_still_raise_storage_unavailable(self, monkeypatch):
        import pytest

        from backend.app.core.utils import DomainError
        from backend.app.storage import minio_store

        for code in ("AccessDenied", "InvalidBucketName"):
            err = self._s3err(code)

            class FakeMinio:
                def bucket_exists(self, name, _e=err):
                    return False

                def make_bucket(self, name, _e=err):
                    raise _e

            monkeypatch.setattr(minio_store, "_client", lambda fm=FakeMinio(): fm)
            with pytest.raises(DomainError) as exc:
                minio_store.ensure_bucket()
            assert exc.value.code == "STORAGE_UNAVAILABLE"

    def test_concurrent_first_bucket_creation_all_succeed(self, monkeypatch):
        import threading

        from backend.app.storage import minio_store

        n_workers = 6
        barrier = threading.Barrier(n_workers)
        lock = threading.Lock()
        state = {"created": False}

        class RaceMinio:
            def bucket_exists(self, name):
                barrier.wait(timeout=5)
                with lock:
                    return state["created"]

            def make_bucket(self, name):
                with lock:
                    if state["created"]:
                        raise self._err()
                    state["created"] = True

            @staticmethod
            def _err():
                from minio.error import S3Error

                return S3Error(
                    None,
                    code="BucketAlreadyOwnedByYou",
                    message="owned",
                    resource="b",
                    request_id="r",
                    host_id="h",
                )

        monkeypatch.setattr(minio_store, "_client", lambda: RaceMinio())
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=n_workers) as ex:
            results = list(ex.map(lambda _: minio_store.ensure_bucket(), range(n_workers)))
        assert all(r == minio_store._bucket() for r in results)
        assert state["created"] is True
