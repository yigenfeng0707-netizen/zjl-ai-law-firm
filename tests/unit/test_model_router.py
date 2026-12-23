"""模型路由层单元测试（SPEC 1.3.5）"""

import pytest

pytestmark = pytest.mark.unit

from orchestrator.model_router import Complexity, MockLLMClient, ModelRouter, Sensitivity  # noqa: E402


class _Settings:
    """覆盖路由决策的配置替身"""

    def __init__(self, **kw):
        from backend.app.core.config import Settings

        base = Settings()
        for k, v in kw.items():
            setattr(base, k, v)
        self._base = base

    def __getattr__(self, name):
        return getattr(self._base, name)


class TestRouting:
    def test_low_tier_model_selected(self):
        s = _Settings(llm_api_base="https://api.example.com/v1", llm_api_key="sk-test")
        router = ModelRouter(settings=s, mock=True)
        result = router.complete("排版任务", complexity=Complexity.LOW, sensitivity=Sensitivity.PUBLIC)
        assert result["meta"]["tier"] == "low"

    def test_mid_tier(self):
        s = _Settings(llm_api_base="https://api.example.com/v1", llm_api_key="sk-test")
        router = ModelRouter(settings=s, mock=True)
        assert router.complete("抽取", complexity=Complexity.MID)["meta"]["tier"] == "mid"

    def test_high_tier(self):
        s = _Settings(llm_api_base="https://api.example.com/v1", llm_api_key="sk-test")
        router = ModelRouter(settings=s, mock=True)
        assert router.complete("风险分析", complexity=Complexity.HIGH)["meta"]["tier"] == "high"

    def test_secret_routes_to_private_when_enabled(self):
        s = _Settings(
            llm_api_base="https://api.example.com/v1",
            llm_api_key="sk-test",
            llm_private_enabled=True,
        )
        router = ModelRouter(settings=s, mock=True)
        cfg, client_cls = router._resolve(Complexity.LOW, Sensitivity.SECRET)
        assert cfg.private is True

    def test_secret_fallback_public_disabled(self):
        """未启用私有模型时，涉密任务必须显式失败而非静默走公域"""
        s = _Settings(llm_api_base="https://api.example.com/v1", llm_api_key="sk-test",
                      llm_private_enabled=False, env="production")
        router = ModelRouter(settings=s, mock=True)
        from backend.app.core.utils import DomainError

        with pytest.raises(DomainError):
            router.complete("涉密分析", complexity=Complexity.HIGH, sensitivity=Sensitivity.SECRET)

    def test_mock_fallback_without_credentials(self):
        s = _Settings(llm_api_base="", llm_api_key="")
        router = ModelRouter(settings=s)
        assert router._force_mock is True

    def test_no_llm_conclusion_in_mock(self):
        s = _Settings()
        router = ModelRouter(settings=s, mock=True)
        result = router.complete("任意", complexity=Complexity.MID)
        assert "不产生任何法律结论" in result["content"]


class TestFallback:
    def test_fallback_used_when_primary_fails(self, monkeypatch):
        s = _Settings(
            llm_api_base="https://api.example.com/v1",
            llm_api_key="sk-test",
            llm_fallback_base="https://api.scnet.cn/api/llm/anthropic/v1/messages",
            llm_fallback_key="sk-scnet",
            llm_fallback_model="SCNet-Max",
        )
        router = ModelRouter(settings=s)

        def boom(self, messages, **kw):
            raise RuntimeError("primary gateway down")

        monkeypatch.setattr(
            "orchestrator.model_router.OpenAICompatibleClient.chat", boom
        )
        captured: dict = {}

        def fallback_chat(self, messages, **kw):
            captured["messages"] = messages
            return {
                "choices": [{"message": {"role": "assistant", "content": "兜底成功"}}],
                "_meta": {"model": "SCNet-Max"},
            }

        monkeypatch.setattr(
            "orchestrator.model_router.AnthropicCompatibleClient.chat", fallback_chat
        )
        result = router.complete("风险分析", complexity=Complexity.HIGH)
        assert result["content"] == "兜底成功"
        assert result["meta"]["fallback"] is True
        assert result["meta"]["fallback_model"] == "SCNet-Max"
        assert result["meta"]["fallback_from"] == "high"
        assert captured["messages"][-1]["content"] == "风险分析"

    def test_fallback_skipped_for_secret(self, monkeypatch):
        s = _Settings(
            llm_api_base="https://api.example.com/v1",
            llm_api_key="sk-test",
            llm_private_enabled=True,
            llm_fallback_base="https://api.scnet.cn/api/llm/anthropic/v1/messages",
            llm_fallback_key="sk-scnet",
        )
        router = ModelRouter(settings=s, mock=True)
        cfg, _ = router._resolve(Complexity.HIGH, Sensitivity.SECRET)
        assert cfg.private is True
        assert router._fallback_config(Sensitivity.SECRET) is None

    def test_no_fallback_when_unconfigured(self, monkeypatch):
        s = _Settings(
            llm_api_base="https://api.example.com/v1",
            llm_api_key="sk-test",
            llm_fallback_base="",
            llm_fallback_key="",
        )
        router = ModelRouter(settings=s)

        def boom(self, messages, **kw):
            raise RuntimeError("primary gateway down")

        monkeypatch.setattr(
            "orchestrator.model_router.OpenAICompatibleClient.chat", boom
        )
        with pytest.raises(RuntimeError):
            router.complete("任务", complexity=Complexity.LOW)
