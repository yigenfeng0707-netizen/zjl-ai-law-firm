"""D0-03 配置模板与生产基线对齐 + D0-04 模型预算护栏 fail-closed 单元测试"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import Mock

import pytest

from backend.app.core.config import Settings
from backend.app.core.utils import DomainError
from orchestrator.model_router import Complexity, ModelRouter, Sensitivity

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]


def _parse_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.split(" #", 1)[0].strip()
    return out


def test_env_example_covers_100_percent_settings_and_clean_endpoints():
    env_path = REPO_ROOT / ".env.example"
    text = env_path.read_text(encoding="utf-8")
    parsed = _parse_env(env_path)
    missing = [f.upper() for f in Settings.model_fields if f.upper() not in parsed]
    assert missing == [], f".env.example 缺少 Settings 字段: {missing}"
    assert "CELERY_PREFETCH_MULTIPLIER" in parsed and parsed["CELERY_PREFETCH_MULTIPLIER"] == "8"

    assert "antdigital" not in text
    assert "minekuai" not in text
    assert "glm-4-" not in text and "embedding-3" not in text
    assert parsed["LLM_EMBED_MODEL"] == "BAAI/bge-m3"

    # 所有 *_KEY 值为空或 change-me 占位说明，禁止真实密钥形态
    key_fields = {k: v for k, v in parsed.items() if k.endswith("_KEY")}
    assert key_fields
    for k, v in key_fields.items():
        assert v == "" or v.lower().startswith("change-me"), f"{k} 非空且非占位说明"
        assert not re.fullmatch(r"(sk|pk)-[A-Za-z0-9]{16,}", v)

    tenant_text = (REPO_ROOT / "ops/deploy/env.tenant.example").read_text(encoding="utf-8")
    tenant_parsed = _parse_env(REPO_ROOT / "ops/deploy/env.tenant.example")
    assert "antdigital" not in tenant_text and "minekuai" not in tenant_text
    assert "glm-4-" not in tenant_text and "embedding-3" not in tenant_text
    assert tenant_parsed["CELERY_PREFETCH_MULTIPLIER"] == "8"
    for k, v in tenant_parsed.items():
        if k.endswith("_KEY"):
            assert v == "" or v.lower().startswith("change-me")


def _make_router(monkeypatch, *, budget: int, fail_closed: bool) -> tuple[ModelRouter, Mock]:
    s = Settings(_env_file=None, secret_key="unit-test-secret-key-32-chars-minimum!!")
    s.llm_api_base = "https://llm-unit-test.local/v1"
    s.llm_api_key = "unit-test-api-key"
    s.llm_low_base = ""
    s.llm_low_key = ""
    s.llm_fallback_base = ""
    s.llm_fallback2_base = ""
    s.llm_daily_token_budget = budget
    s.llm_budget_fail_closed = fail_closed
    router = ModelRouter(settings=s)
    router._force_mock = False

    http_client = Mock()
    http_client.chat.return_value = {
        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        "usage": {"total_tokens": 10},
    }
    client_cls = Mock(return_value=http_client)
    monkeypatch.setattr("orchestrator.model_router.OpenAICompatibleClient", client_cls)
    return router, client_cls


def test_budget_exceeded_raises_and_zero_http_calls(monkeypatch):
    from backend.app.security import redis_client as rc

    fake_redis = Mock()
    fake_redis.get.return_value = "500"
    monkeypatch.setattr(rc, "get_redis", lambda: fake_redis)
    router, client_cls = _make_router(monkeypatch, budget=100, fail_closed=False)
    with pytest.raises(DomainError) as ei:
        router.complete("测试", complexity=Complexity.LOW, sensitivity=Sensitivity.PUBLIC)
    assert ei.value.code == "LLM_BUDGET_EXCEEDED"
    client_cls.assert_not_called()


def test_budget_redis_error_fail_closed_blocks_without_http(monkeypatch):
    from backend.app.security import redis_client as rc

    def _boom():
        raise ConnectionError("redis down")

    monkeypatch.setattr(rc, "get_redis", _boom)
    router, client_cls = _make_router(monkeypatch, budget=1000, fail_closed=True)
    with pytest.raises(DomainError) as ei:
        router.complete("测试", complexity=Complexity.LOW, sensitivity=Sensitivity.PUBLIC)
    assert ei.value.code == "LLM_BUDGET_UNAVAILABLE"
    client_cls.assert_not_called()  # 0 次 HTTP 客户端实例化与调用


def test_budget_redis_error_fail_open_allows_and_logs_warning(monkeypatch, caplog):
    import logging

    from backend.app.security import redis_client as rc

    def _boom():
        raise ConnectionError("redis down")

    monkeypatch.setattr(rc, "get_redis", _boom)
    router, client_cls = _make_router(monkeypatch, budget=1000, fail_closed=False)
    with caplog.at_level(logging.WARNING, logger="orchestrator.model_router"):
        resp = router.complete("测试", complexity=Complexity.LOW, sensitivity=Sensitivity.PUBLIC)
    assert resp["content"] == "ok"
    assert client_cls.call_count == 1 and client_cls.return_value.chat.call_count == 1
    assert any("llm_budget_redis_unavailable_fail_open" in r.getMessage() for r in caplog.records)


def test_secret_sensitivity_fallback_never_points_to_public_domain():
    s = Settings(_env_file=None, secret_key="unit-test-secret-key-32-chars-minimum!!")
    s.llm_private_enabled = False
    s.llm_fallback_base = "https://public-fallback.example.com/v1"
    s.llm_fallback_key = "public-key"
    s.llm_fallback_model = "u2-flash"
    router = ModelRouter(settings=s)
    with pytest.raises(DomainError) as ei:
        router.complete("涉密", complexity=Complexity.HIGH, sensitivity=Sensitivity.SECRET)
    assert ei.value.code == "SECRET_NO_PRIVATE_MODEL"
    assert router._fallback_configs(Sensitivity.SECRET) == []
