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
            llm_fallback_protocol="anthropic",
            llm_fallback2_base="",
            llm_fallback2_key="",
            llm_fallback2_model="",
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
            llm_fallback_model="",
            llm_fallback2_base="",
            llm_fallback2_key="",
            llm_fallback2_model="",
        )
        router = ModelRouter(settings=s)

        def boom(self, messages, **kw):
            raise RuntimeError("primary gateway down")

        monkeypatch.setattr(
            "orchestrator.model_router.OpenAICompatibleClient.chat", boom
        )
        with pytest.raises(RuntimeError):
            router.complete("任务", complexity=Complexity.LOW)


class _FakeResp:
    """httpx 响应替身：模拟网关 4xx/错误体/空正文"""

    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx

            req = httpx.Request("POST", "https://gw.test/v1/chat/completions")
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=req,
                response=httpx.Response(self.status_code, request=req),
            )


def _fallback_settings(**kw):
    return _Settings(
        llm_api_base="https://api.example.com/v1",
        llm_api_key="sk-test",
        llm_fallback_base="https://api.scnet.cn/api/llm/anthropic/v1/messages",
        llm_fallback_key="sk-scnet",
        llm_fallback_model="SCNet-Max",
        llm_fallback_protocol="anthropic",
        llm_fallback2_base="",
        llm_fallback2_key="",
        llm_fallback2_model="",
        **kw,
    )


class TestGatewayErrors:
    def test_primary_401_triggers_fallback(self, monkeypatch):
        """主网关 401/400 等 4xx 必须显式失败并触发兜底，而非静默返回错误体"""
        monkeypatch.setattr(
            "httpx.Client.post",
            lambda self, url, **kw: _FakeResp(401, {"error": {"message": "invalid api key"}}),
        )
        called: dict = {}

        def fallback_chat(self, messages, **kw):
            called["n"] = called.get("n", 0) + 1
            return {
                "choices": [{"message": {"role": "assistant", "content": "兜底成功"}}],
                "_meta": {"model": "SCNet-Max"},
            }

        monkeypatch.setattr(
            "orchestrator.model_router.AnthropicCompatibleClient.chat", fallback_chat
        )
        router = ModelRouter(settings=_fallback_settings())
        result = router.complete("任务", complexity=Complexity.MID)
        assert called.get("n") == 1
        assert result["content"] == "兜底成功"
        assert result["meta"]["fallback"] is True
        assert "401" in result["meta"]["fallback_error"]

    def test_primary_missing_choices_triggers_fallback(self, monkeypatch):
        """主网关返回 200 但缺少 choices（异常错误体）时同样走兜底"""
        monkeypatch.setattr(
            "httpx.Client.post",
            lambda self, url, **kw: _FakeResp(200, {"error": "quota exceeded"}),
        )
        monkeypatch.setattr(
            "orchestrator.model_router.AnthropicCompatibleClient.chat",
            lambda self, messages, **kw: {
                "choices": [{"message": {"role": "assistant", "content": "兜底成功"}}],
                "_meta": {"model": "SCNet-Max"},
            },
        )
        router = ModelRouter(settings=_fallback_settings())
        result = router.complete("任务", complexity=Complexity.LOW)
        assert result["content"] == "兜底成功"
        assert result["meta"]["fallback"] is True

    def test_fallback_402_raises_not_silent(self, monkeypatch):
        """兜底网关 402 余额不足：必须抛错，禁止当作空内容成功返回"""
        import httpx

        from orchestrator.model_router import AnthropicCompatibleClient, ModelConfig

        monkeypatch.setattr(
            "httpx.Client.post",
            lambda self, url, **kw: _FakeResp(
                402, {"error": {"message": "Insufficient Balance", "type": "invalid_request_error"}}
            ),
        )
        cfg = ModelConfig(
            tier="fallback",
            model="SCNet-Max",
            api_base="https://api.scnet.cn/api/llm/anthropic/v1/messages",
            api_key="sk-scnet",
        )
        with pytest.raises(httpx.HTTPStatusError):
            AnthropicCompatibleClient(cfg).chat([{"role": "user", "content": "hi"}])

    def test_fallback_empty_content_raises(self, monkeypatch):
        """兜底网关 200 但无正文：视为失败，禁止空结论流入编排"""
        from orchestrator.model_router import AnthropicCompatibleClient, ModelConfig

        monkeypatch.setattr(
            "httpx.Client.post",
            lambda self, url, **kw: _FakeResp(200, {"content": []}),
        )
        cfg = ModelConfig(
            tier="fallback",
            model="SCNet-Max",
            api_base="https://api.scnet.cn/api/llm/anthropic/v1/messages",
            api_key="sk-scnet",
        )
        with pytest.raises(ValueError, match="空内容"):
            AnthropicCompatibleClient(cfg).chat([{"role": "user", "content": "hi"}])

    def test_anthropic_success_maps_content(self, monkeypatch):
        """Anthropic 兼容响应多 content 块拼接为 OpenAI choices 结构"""
        from orchestrator.model_router import AnthropicCompatibleClient, ModelConfig

        monkeypatch.setattr(
            "httpx.Client.post",
            lambda self, url, **kw: _FakeResp(
                200,
                {"content": [{"type": "text", "text": "收到"}, {"type": "text", "text": "。"}]},
            ),
        )
        cfg = ModelConfig(
            tier="fallback",
            model="SCNet-Max",
            api_base="https://api.scnet.cn/api/llm/anthropic/v1/messages",
            api_key="sk-scnet",
        )
        data = AnthropicCompatibleClient(cfg).chat([{"role": "user", "content": "hi"}])
        assert data["choices"][0]["message"]["content"] == "收到。"
        assert data["_meta"]["provider"] == "anthropic"

    def test_primary_empty_content_triggers_fallback(self, monkeypatch):
        """主网关 200 但 content 为空（推理模型 token 耗尽）必须走兜底，禁止空结论"""
        monkeypatch.setattr(
            "httpx.Client.post",
            lambda self, url, **kw: _FakeResp(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "reasoning_content": "思考过程占满 token",
                            },
                            "finish_reason": "length",
                        }
                    ]
                },
            ),
        )
        monkeypatch.setattr(
            "orchestrator.model_router.AnthropicCompatibleClient.chat",
            lambda self, messages, **kw: {
                "choices": [{"message": {"role": "assistant", "content": "兜底成功"}}],
                "_meta": {"model": "SCNet-Max"},
            },
        )
        router = ModelRouter(settings=_fallback_settings())
        result = router.complete("任务", complexity=Complexity.LOW)
        assert result["content"] == "兜底成功"
        assert result["meta"]["fallback"] is True
        assert "空正文" in result["meta"]["fallback_error"]


class TestFallbackChain:
    def test_openai_protocol_and_second_fallback(self, monkeypatch):
        """一级兜底(OpenAI 兼容)失败后应继续尝试二级兜底，并记录最终兜底模型"""
        from orchestrator.model_router import OpenAICompatibleClient

        s = _Settings(
            llm_api_base="https://primary.test/v1",
            llm_api_key="sk-p",
            llm_low_base="",
            llm_low_key="",
            llm_mid_base="",
            llm_mid_key="",
            llm_high_base="",
            llm_high_key="",
            llm_fallback_base="https://ant.test/v1",
            llm_fallback_key="sk-a",
            llm_fallback_model="deepseek-v4.1-flash-1214",
            llm_fallback_protocol="openai",
            llm_fallback2_base="https://sense.test/v1",
            llm_fallback2_key="sk-s",
            llm_fallback2_model="sensenova-6.8-flash-lite",
            llm_fallback2_protocol="openai",
        )
        router = ModelRouter(settings=s)
        cfgs = router._fallback_configs(Sensitivity.INTERNAL)
        assert [c[1] for c in cfgs] == [OpenAICompatibleClient, OpenAICompatibleClient]

        calls: list[str] = []

        def fake_chat(self, messages, **kw):
            calls.append(self.config.api_base)
            if self.config.api_base == "https://primary.test/v1":
                raise RuntimeError("primary down")
            if self.config.api_base == "https://ant.test/v1":
                raise RuntimeError("fallback1 402")
            return {
                "choices": [{"message": {"role": "assistant", "content": "二级兜底成功"}}],
                "_meta": {"model": self.config.model},
            }

        monkeypatch.setattr(
            "orchestrator.model_router.OpenAICompatibleClient.chat", fake_chat
        )
        result = router.complete("任务", complexity=Complexity.LOW)
        assert calls == [
            "https://primary.test/v1",
            "https://ant.test/v1",
            "https://sense.test/v1",
        ]
        assert result["content"] == "二级兜底成功"
        assert result["meta"]["fallback"] is True
        assert result["meta"]["fallback_model"] == "sensenova-6.8-flash-lite"
        assert "primary down" in result["meta"]["fallback_error"]

    def test_second_fallback_skipped_when_first_succeeds(self, monkeypatch):
        s = _Settings(
            llm_api_base="https://primary.test/v1",
            llm_api_key="sk-p",
            llm_low_base="",
            llm_low_key="",
            llm_mid_base="",
            llm_mid_key="",
            llm_high_base="",
            llm_high_key="",
            llm_fallback_base="https://ant.test/v1",
            llm_fallback_key="sk-a",
            llm_fallback_model="deepseek-v4.1-flash-1214",
            llm_fallback_protocol="openai",
            llm_fallback2_base="https://sense.test/v1",
            llm_fallback2_key="sk-s",
            llm_fallback2_model="sensenova-6.8-flash-lite",
            llm_fallback2_protocol="openai",
        )
        router = ModelRouter(settings=s)
        calls: list[str] = []

        def fake_chat(self, messages, **kw):
            calls.append(self.config.api_base)
            if self.config.api_base == "https://primary.test/v1":
                raise RuntimeError("primary down")
            return {
                "choices": [{"message": {"role": "assistant", "content": "一级兜底成功"}}],
                "_meta": {"model": self.config.model},
            }

        monkeypatch.setattr(
            "orchestrator.model_router.OpenAICompatibleClient.chat", fake_chat
        )
        result = router.complete("任务", complexity=Complexity.MID)
        assert calls == ["https://primary.test/v1", "https://ant.test/v1"]
        assert result["meta"]["fallback_model"] == "deepseek-v4.1-flash-1214"
