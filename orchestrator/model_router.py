"""
模型路由层（SPEC 1.3.5 模型路由生产级SPEC）

按任务复杂度分流：
- 低复杂度（检索、排版、统计）→ 低成本通用模型
- 中复杂度（事实抽取、文书草稿）→ 中端推理模型
- 高复杂度（风险分析、法律关系解析）→ 高端强推理模型
- 涉密高敏感任务 → 纯私有化本地模型，零公域调用（铁律⑥）

OpenAI 兼容协议，端点/密钥全部走配置；Mock 适配器供无密钥环境验证。
"""

from __future__ import annotations

import enum
import json
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from backend.app.core.config import get_settings


class Complexity(str, enum.Enum):
    LOW = "low"
    MID = "mid"
    HIGH = "high"


class Sensitivity(str, enum.Enum):
    PUBLIC = "public"
    INTERNAL = "internal"
    SECRET = "secret"


@dataclass
class ModelConfig:
    tier: str
    model: str
    api_base: str
    api_key: str
    private: bool = False


class LLMClient(Protocol):
    def chat(self, messages: list[dict], **kwargs) -> dict: ...


class OpenAICompatibleClient:
    """OpenAI 兼容客户端（z.ai / Ollama / 其他网关通用）"""

    def __init__(self, config: ModelConfig, timeout: float = 300.0):
        self.config = config
        self._timeout = timeout

    def chat(self, messages: list[dict], **kwargs) -> dict:
        url = f"{self.config.api_base.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        payload = {"model": self.config.model, "messages": messages, **kwargs}
        started = time.perf_counter()
        last_err: Exception | None = None
        for attempt in range(3):  # 429/5xx 退避重试（网关限流保护）
            try:
                with httpx.Client(timeout=self._timeout) as client:
                    resp = client.post(url, json=payload, headers=headers)
                if resp.status_code == 429 or resp.status_code >= 500:
                    resp.raise_for_status()
                latency_ms = (time.perf_counter() - started) * 1000
                data = resp.json()
                data["_meta"] = {"tier": self.config.tier, "latency_ms": round(latency_ms, 1), "model": self.config.model}
                return data
            except httpx.HTTPStatusError as e:
                last_err = e
                if e.response.status_code not in (429, 502, 503, 504) or attempt == 2:
                    raise
                time.sleep(2.0 * (2 ** attempt))
        raise last_err  # pragma: no cover


class MockLLMClient:
    """无密钥环境的回退客户端：返回确定性占位（严禁用于生产法律结论）"""

    def __init__(self, config: ModelConfig):
        self.config = config

    def chat(self, messages: list[dict], **kwargs) -> dict:
        last = messages[-1]["content"] if messages else ""
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": f"[MOCK/{self.config.tier}] 已收到任务（{len(last)} 字符）。"
                        "当前为 Mock 模式，不产生任何法律结论。",
                    }
                }
            ],
            "_meta": {"tier": self.config.tier, "latency_ms": 0.1, "model": self.config.model, "mock": True},
        }


class ModelRouter:
    """模型路由核心：复杂度 + 敏感度 → 具体模型实例"""

    def __init__(self, settings=None, mock: bool | None = None):
        self.settings = settings or get_settings()
        # 未配置端点/密钥时自动降级 Mock（生产环境禁止）
        self._force_mock = (
            mock if mock is not None
            else (not self.settings.llm_api_base or not self.settings.llm_api_key)
        )

    def _resolve(self, complexity: Complexity, sensitivity: Sensitivity) -> tuple[ModelConfig, type[LLMClient]]:
        s = self.settings
        # 铁律⑥：涉密任务必须走私有化模型；未配置时失败安全（拒绝执行，禁止静默走公域）
        if sensitivity == Sensitivity.SECRET:
            if not s.llm_private_enabled:
                from backend.app.core.utils import DomainError

                raise DomainError(
                    "涉密任务必须使用私有化模型，但 LLM_PRIVATE_ENABLED=false（SPEC 铁律⑥：禁止公域外流）",
                    code="SECRET_NO_PRIVATE_MODEL",
                )
            return (
                ModelConfig(
                    tier="private",
                    model=s.llm_private_model,
                    api_base=s.llm_private_base,
                    api_key="local",
                    private=True,
                ),
                OpenAICompatibleClient,
            )
        mapping = {
            Complexity.LOW: (s.llm_low_model, "low", s.llm_low_base or s.llm_api_base, s.llm_low_key or s.llm_api_key),
            Complexity.MID: (s.llm_mid_model, "mid", s.llm_mid_base or s.llm_api_base, s.llm_mid_key or s.llm_api_key),
            Complexity.HIGH: (s.llm_high_model, "high", s.llm_high_base or s.llm_api_base, s.llm_high_key or s.llm_api_key),
        }
        model, tier, base, key = mapping[complexity]
        cfg = ModelConfig(tier=tier, model=model, api_base=base, api_key=key)
        client_cls = MockLLMClient if (self._force_mock and not s.is_production) else OpenAICompatibleClient
        return cfg, client_cls

    def complete(
        self,
        prompt: str,
        *,
        complexity: Complexity = Complexity.MID,
        sensitivity: Sensitivity = Sensitivity.INTERNAL,
        system: str | None = None,
        **kwargs,
    ) -> dict:
        """统一调用入口；返回 {content, meta}"""
        cfg, client_cls = self._resolve(complexity, sensitivity)
        messages: list[dict] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        client = client_cls(cfg)
        data = client.chat(messages, **kwargs)
        content = data["choices"][0]["message"]["content"]
        return {"content": content, "meta": data.get("_meta", {})}

    def structured_complete(
        self,
        prompt: str,
        *,
        complexity: Complexity,
        sensitivity: Sensitivity,
        schema_hint: dict | None = None,
    ) -> dict:
        """带 JSON 约束的调用（Agent 结构化输出用）"""
        sys_prompt = (
            "你是法律业务编排引擎的专家节点。严格输出 JSON，不得输出法律结论性承诺。"
        )
        if schema_hint:
            sys_prompt += f"\n输出模式参考：{json.dumps(schema_hint, ensure_ascii=False)}"
        result = self.complete(prompt, complexity=complexity, sensitivity=sensitivity, system=sys_prompt)
        return result


# 模块级单例
_router: ModelRouter | None = None


def get_model_router() -> ModelRouter:
    global _router
    if _router is None:
        _router = ModelRouter()
    return _router
