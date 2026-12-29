"""R4-02 交付工具链与 R4 案件编号并发分配辅助单测"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime

import pytest

from backend.app.db.session import get_session_sync
from backend.app.models import Case, Tenant
from backend.app.tenant.context import cross_tenant_scope, tenant_context

pytestmark = pytest.mark.unit


def test_build_delivery_bundle_excludes_env_and_manifest_matches(tmp_path):
    from scripts.build_delivery_bundle import build_bundle

    out = tmp_path / "bundle.zip"
    info = build_bundle(out, include_dist=False)
    assert info["file_count"] > 50

    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert ".env" not in names and not any(n.startswith(".env.") and n != ".env.example" for n in names)
        assert ".env.example" in names
        manifest_text = zf.read("MANIFEST.sha256").decode("utf-8")
        manifest = {path: sha for sha, path in (line.split("  ", 1) for line in manifest_text.strip().splitlines())}
        assert len(manifest) == info["file_count"]
        for rel, expected_sha in manifest.items():
            data = zf.read(rel)
            if rel.endswith(".sh"):
                assert b"\r\n" not in data, f"{rel} 含 CRLF"
            assert hashlib.sha256(data).hexdigest() == expected_sha
        meta = json.loads(zf.read("BUNDLE_INFO.json").decode("utf-8"))
        assert meta["file_count"] == info["file_count"]


def test_provision_tenant_idempotent(monkeypatch, tmp_path):
    import urllib.error

    from scripts import provision_tenant as pt

    state: dict = {"exists": False, "post_count": 0, "patch_count": 0}

    class FakeResp:
        status = 200

        def __init__(self, payload: dict):
            self._b = json.dumps(payload).encode()

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=60):
        url = req.full_url
        method = req.get_method()
        assert req.get_header("X-request-nonce"), f"{method} {url} 缺少 X-Request-Nonce"
        if url.endswith("/auth/login"):
            return FakeResp({"access_token": "tok-test"})
        if url.endswith("/tenants") and method == "POST":
            state["exists"] = True
            state["post_count"] += 1
            return FakeResp(
                {"tenant": {"tenant_id": "firm_u1", "name": "FirmU1", "status": "active"}, "admin_user_id": "usr_1"}
            )
        if "/tenants/firm_u1" in url and method == "GET":
            if state["exists"]:
                return FakeResp(
                    {"tenant_id": "firm_u1", "name": "FirmU1", "status": "active", "max_cases": 10, "max_users": 5}
                )
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b'{"code":"TENANT_NOT_FOUND"}'))
        if "/tenants/firm_u1" in url and method == "PATCH":
            state["patch_count"] += 1
            return FakeResp({"tenant_id": "firm_u1", "name": "FirmU1", "status": "active"})
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr(pt.urllib.request, "urlopen", fake_urlopen)
    base_args = [
        "--base-url",
        "http://127.0.0.1:8799",
        "--username",
        "admin",
        "--password",
        "Secret123!",
        "--tenant-id",
        "firm_u1",
        "--name",
        "FirmU1",
        "--max-cases",
        "10",
        "--max-users",
        "5",
        "--admin-username",
        "admin_f1",
        "--admin-password",
        "AdminPass123!",
        "--admin-email",
        "a1@f1.cn",
    ]
    out1 = tmp_path / "r1.json"
    out2 = tmp_path / "r2.json"
    assert pt.main([*base_args, "--out", str(out1)]) == 0
    assert pt.main([*base_args, "--out", str(out2)]) == 0
    r1 = json.loads(out1.read_text(encoding="utf-8"))
    r2 = json.loads(out2.read_text(encoding="utf-8"))
    assert r1["created"] is True and r1["admin_user_id"] == "usr_1"
    assert r2["created"] is False
    assert state["post_count"] == 1


def test_next_case_no_scoped_by_tenant_and_year():
    from backend.app.api.v1.cases import _next_case_no

    year = datetime.now(UTC).year
    from backend.app.core.utils import gen_id
    from backend.app.crypto.service import encrypt_field
    from backend.app.models import Client

    db = get_session_sync()
    try:
        with tenant_context("default"):
            cli = Client(
                id=gen_id("ltc_"), name_encrypted=encrypt_field("编号测试客户"), is_enterprise=True, tenant_id="default"
            )
            db.add(cli)
            db.flush()
            db.add(Case(case_no=f"ZJL-{year}-00001", title="案1", client_id=cli.id, tenant_id="default"))
            db.add(Case(case_no=f"ZJL-{year}-00002", title="案2", client_id=cli.id, tenant_id="default"))
            db.flush()
            no_def = _next_case_no(db)
        with cross_tenant_scope():
            if db.get(Tenant, "other_t") is None:
                db.add(Tenant(id="other_t", name="other_t"))
                db.commit()
        with tenant_context("other_t"):
            # 另一租户已有 3 案，独立分配 00004，不受 default 2 案影响
            for i in range(1, 4):
                db.add(Case(case_no=f"ZJL-{year}-{i:05d}", title=f"B租户案{i}", client_id=cli.id, tenant_id="other_t"))
            db.flush()
            no_other = _next_case_no(db)
        assert no_def == f"ZJL-{year}-00003"
        assert no_other == f"ZJL-{year}-00004"
        db.rollback()
    finally:
        db.close()


def test_unit_economics_model_math_and_40pct_rule():
    from scripts.unit_economics_r4 import compute_unit_economics

    res = compute_unit_economics(price_annual=36000, infra_monthly=500, cases=60, llm_per_case=10, max_users=10)
    # 月收入 3000；LLM 600 + infra 500 = 1100；成本占比 36.67%，毛利率 63.33%
    assert res["direct_cost_monthly_cny"] == 1100.0
    assert res["meets_40pct_cost_ceiling"] is True
    assert abs(res["gross_margin_pct"] - 63.33) < 0.05
    assert res["per_case_full_cost_cny"] == round(10 + 500 / 60, 2)

    high = compute_unit_economics(price_annual=36000, infra_monthly=500, cases=200, llm_per_case=10, max_users=10)
    assert high["meets_40pct_cost_ceiling"] is False


def test_audit_long_action_clipped_and_chain_intact():
    from backend.app.audit.service import verify_chain, write_audit

    db = get_session_sync()
    try:
        long_action = "GET /api/v1/doc-workbench/cases/case_" + "a" * 32 + "/workspaces/" + "b" * 30
        row = write_audit(db, trace_id="trc_clip_test", action=long_action, request_path="/" + "p" * 120)
        db.flush()
        assert len(row.action) == 64
        assert len(row.request_path or "") == 121
        ok, _, _ = verify_chain(db)
        assert ok is True
        db.rollback()
    finally:
        db.close()


def test_case_document_summary_embedding_uses_vectorortext():
    from backend.app.models import CaseDocument, VectorOrText

    assert isinstance(CaseDocument.__table__.c.summary_embedding.type, VectorOrText)
