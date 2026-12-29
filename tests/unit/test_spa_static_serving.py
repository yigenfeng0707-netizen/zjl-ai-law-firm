"""单容器 SPA 静态托管与 /health 版本标识单元测试（ModelScope 部署模式）"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import get_settings
from backend.app.db.session import get_db
from backend.app.main import create_app

pytestmark = pytest.mark.unit

INDEX_HTML = "<!doctype html><html><body><div id='root'>ZJL_SPA_MARKER</div></body></html>"


class _OkDB:
    def execute(self, *_args, **_kwargs):
        return True


@pytest.fixture()
def spa_dir(tmp_path: Path, monkeypatch):
    dist = tmp_path / "web_dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('zjl-spa-asset');", encoding="utf-8")
    (tmp_path / "outside_secret.txt").write_text("OUTSIDE_SECRET_CONTENT", encoding="utf-8")
    monkeypatch.setenv("WEB_DIST_DIR", str(dist))
    monkeypatch.setenv("APP_VERSION", "test-sha-123456")
    get_settings.cache_clear()
    yield dist
    get_settings.cache_clear()


def _client() -> TestClient:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: _OkDB()
    return TestClient(app, base_url="http://testserver")


def test_spa_root_assets_and_frontend_fallback(spa_dir):
    client = _client()
    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "ZJL_SPA_MARKER" in r_root.text
    assert "text/html" in r_root.headers["content-type"]

    r_spa = client.get("/cases/some-client-route")
    assert r_spa.status_code == 200
    assert "ZJL_SPA_MARKER" in r_spa.text

    r_js = client.get("/assets/app.js")
    assert r_js.status_code == 200
    assert "zjl-spa-asset" in r_js.text
    assert "ZJL_SPA_MARKER" not in r_js.text


def test_spa_unknown_api_returns_json_404_and_traversal_blocked(spa_dir):
    client = _client()
    r_api = client.get("/api/v1/no-such-endpoint")
    assert r_api.status_code == 404
    assert "application/json" in r_api.headers["content-type"]
    assert r_api.json()["code"] == "HTTP_ERROR"
    assert "ZJL_SPA_MARKER" not in r_api.text

    for path in ("/%2e%2e/outside_secret.txt", "/assets/%2e%2e/%2e%2e/outside_secret.txt"):
        r_tr = client.get(path)
        assert "OUTSIDE_SECRET_CONTENT" not in r_tr.text

    assert client.get("/docs").status_code == 200


def test_health_exposes_app_version(spa_dir):
    client = _client()
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["version"] == "test-sha-123456"


def test_root_json_metadata_when_spa_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("WEB_DIST_DIR", str(tmp_path / "nonexistent-dist"))
    get_settings.cache_clear()
    try:
        client = _client()
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert r_root.headers["content-type"].startswith("application/json")
        assert r_root.json()["spec"] == "SPEC V1.0"
        assert client.get("/cases").status_code == 404
    finally:
        get_settings.cache_clear()
