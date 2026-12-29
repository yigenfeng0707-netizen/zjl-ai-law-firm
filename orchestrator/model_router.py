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
import logging
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from backend.app.core.config import get_settings

logger = logging.getLogger(__name__)


class Complexity(str, enum.Enum):
    LOW = "low"
    MID = "mid"
    HIGH = "high"


class Sensitivity(str, enum.Enum):
    PUBLIC = "public"
    INTERNAL = "internal"
    SECRET = "secret"  # noqa: S105 敏感度枚举值（非口令）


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
                if resp.status_code >= 400:
                    resp.raise_for_status()
                latency_ms = (time.perf_counter() - started) * 1000
                data = resp.json()
                if not isinstance(data, dict) or not data.get("choices"):
                    # 4xx 错误体（如 {"error": ...}）没有 choices：必须显式失败，交给上层兜底
                    raise ValueError(f"LLM 网关响应缺少 choices: {str(data)[:200]}")
                data["_meta"] = {
                    "tier": self.config.tier,
                    "latency_ms": round(latency_ms, 1),
                    "model": self.config.model,
                }
                return data
            except httpx.HTTPStatusError as e:
                last_err = e
                if e.response.status_code not in (429, 502, 503, 504) or attempt == 2:
                    raise
                time.sleep(2.0 * (2**attempt))
        raise last_err  # pragma: no cover


class AnthropicCompatibleClient:
    """Anthropic 兼容客户端（国家超算中心 SCNet 等的 /v1/messages 端点）"""

    def __init__(self, config: ModelConfig, timeout: float = 300.0):
        self.config = config
        self._timeout = timeout

    def chat(self, messages: list[dict], **kwargs) -> dict:
        url = self.config.api_base.rstrip("/")
        headers = {
            "x-api-key": self.config.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": self.config.model,
            "messages": messages,
            "max_tokens": int(kwargs.pop("max_tokens", 8192)),
        }
        for k in ("temperature", "top_p"):
            if k in kwargs:
                payload[k] = kwargs[k]
        started = time.perf_counter()
        last_err: Exception | None = None
        for attempt in range(3):  # 429/5xx 退避重试（网关限流保护）
            try:
                with httpx.Client(timeout=self._timeout) as client:
                    resp = client.post(url, json=payload, headers=headers)
                if resp.status_code >= 400:
                    resp.raise_for_status()
                latency_ms = (time.perf_counter() - started) * 1000
                data = resp.json()
                if not isinstance(data, dict) or "error" in data:
                    raise ValueError(f"兜底网关返回错误体: {str(data)[:200]}")
                text = "".join(b.get("text", "") for b in data.get("content", []) if isinstance(b, dict))
                if not text.strip():
                    # 余额不足/内容被截断等情况可能返回 200 但无正文：视为失败，禁止空结论流入编排
                    raise ValueError(f"兜底网关返回空内容: {str(data)[:200]}")
                return {
                    "choices": [{"message": {"role": "assistant", "content": text}}],
                    "_meta": {
                        "tier": self.config.tier,
                        "latency_ms": round(latency_ms, 1),
                        "model": self.config.model,
                        "provider": "anthropic",
                    },
                }
            except httpx.HTTPStatusError as e:
                last_err = e
                if e.response.status_code not in (429, 502, 503, 504) or attempt == 2:
                    raise
                time.sleep(2.0 * (2**attempt))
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
            mock if mock is not None else (not self.settings.llm_api_base or not self.settings.llm_api_key)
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
            Complexity.HIGH: (
                s.llm_high_model,
                "high",
                s.llm_high_base or s.llm_api_base,
                s.llm_high_key or s.llm_api_key,
            ),
        }
        model, tier, base, key = mapping[complexity]
        cfg = ModelConfig(tier=tier, model=model, api_base=base, api_key=key)
        client_cls = MockLLMClient if (self._force_mock and not s.is_production) else OpenAICompatibleClient
        return cfg, client_cls

    @staticmethod
    def _fallback_client(protocol: str) -> type[LLMClient]:
        return AnthropicCompatibleClient if (protocol or "openai").lower() == "anthropic" else OpenAICompatibleClient

    def _fallback_configs(self, sensitivity: Sensitivity) -> list[tuple[ModelConfig, type[LLMClient]]]:
        """兜底配置链：主网关失败时依次尝试（仅限公域任务；铁律⑥涉密禁止公域兜底）"""
        s = self.settings
        if sensitivity == Sensitivity.SECRET:
            return []
        out: list[tuple[ModelConfig, type[LLMClient]]] = []
        for idx, (proto, base, key, model) in enumerate(
            (
                (
                    getattr(s, "llm_fallback_protocol", "openai"),
                    s.llm_fallback_base,
                    s.llm_fallback_key,
                    s.llm_fallback_model,
                ),
                (
                    getattr(s, "llm_fallback2_protocol", "openai"),
                    getattr(s, "llm_fallback2_base", ""),
                    getattr(s, "llm_fallback2_key", ""),
                    getattr(s, "llm_fallback2_model", ""),
                ),
            ),
            start=1,
        ):
            if not (base and key and model):
                continue
            out.append(
                (
                    ModelConfig(
                        tier=f"fallback{idx}" if idx > 1 else "fallback",
                        model=model,
                        api_base=base,
                        api_key=key,
                    ),
                    self._fallback_client(proto),
                )
            )
        return out

    def _fallback_config(self, sensitivity: Sensitivity) -> tuple[ModelConfig, type[LLMClient]] | None:
        """兼容入口：返回一级兜底配置（无则 None）"""
        cfgs = self._fallback_configs(sensitivity)
        return cfgs[0] if cfgs else None

    def _budget_key(self) -> str:
        from datetime import date

        return f"zjl:llm:tokens:{date.today().isoformat()}"

    def _enforce_budget(self) -> None:
        """全局日 token 预算护栏（SPEC SEC-04 / DS-03）。

        默认 Redis 异常时记录 warning 放行（保持开发/测试兼容）；
        LLM_BUDGET_FAIL_CLOSED=true 时抛 LLM_BUDGET_UNAVAILABLE 拒绝调用（生产建议开启）。
        """
        budget = int(getattr(self.settings, "llm_daily_token_budget", 0) or 0)
        if budget <= 0:
            return
        try:
            from backend.app.security.redis_client import get_redis

            used = int(get_redis().get(self._budget_key()) or 0)
        except Exception as e:  # noqa: BLE001
            if bool(getattr(self.settings, "llm_budget_fail_closed", False)):
                from backend.app.core.utils import DomainError

                raise DomainError(
                    "预算计数存储（Redis）不可用，按 fail-closed 策略拒绝本次 LLM 调用",
                    code="LLM_BUDGET_UNAVAILABLE",
                ) from e
            logger.warning("llm_budget_redis_unavailable_fail_open error=%.200s", str(e)[:200])
            return
        if used >= budget:
            from backend.app.core.utils import DomainError

            raise DomainError(
                f"LLM 日 token 预算已用尽（{used}/{budget}），请明日再试或调整预算",
                code="LLM_BUDGET_EXCEEDED",
            )

    def _record_usage(self, data: dict, content: str, prompt: str) -> None:
        budget = int(getattr(self.settings, "llm_daily_token_budget", 0) or 0)
        if budget <= 0:
            return
        usage = data.get("usage") if isinstance(data, dict) else None
        total = 0
        if isinstance(usage, dict):
            total = int(usage.get("total_tokens") or 0) or int(usage.get("input_tokens") or 0) + int(
                usage.get("output_tokens") or 0
            )
        if total <= 0:
            total = max(1, (len(prompt) + len(content)) // 2)  # 无 usage 时按字符估算
        try:
            from backend.app.security.redis_client import get_redis

            r = get_redis()
            key = self._budget_key()
            r.incrby(key, total)
            r.expire(key, 2 * 86400)
        except Exception:  # noqa: BLE001, S110
            pass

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
        self._enforce_budget()
        from backend.app.observability.cost import enforce_cost_budget

        enforce_cost_budget(settings=self.settings)
        timeout = getattr(self.settings, "llm_timeout_seconds", 60.0)
        client = MockLLMClient(cfg) if client_cls is MockLLMClient else client_cls(cfg, timeout=timeout)

        def _extract(d: dict) -> str:
            choices = d.get("choices") if isinstance(d, dict) else None
            if not choices or not isinstance(choices[0], dict):
                raise ValueError(f"LLM 响应缺少 choices: {str(d)[:200]}")
            content = choices[0].get("message", {}).get("content", "")
            if not isinstance(content, str) or not content.strip():
                # 推理模型 token 被 reasoning_content 耗尽时会返回 200 + 空正文，必须视为失败
                finish = choices[0].get("finish_reason")
                raise ValueError(f"LLM 返回空正文 finish_reason={finish}: {str(d)[:200]}")
            return content

        try:
            data = client.chat(messages, **kwargs)
            content = _extract(data)
        except Exception as e:
            # 主网关失败 → 依次切换兜底网关（涉密任务不走公域兜底）
            fallbacks = self._fallback_configs(sensitivity)
            if not fallbacks:
                raise
            last_err: Exception = e
            for fb_cfg, fb_cls in fallbacks:
                try:
                    logger.warning(
                        "llm_primary_failed_fallback tier=%s model=%s error=%.200s fallback_model=%s",
                        cfg.tier,
                        cfg.model,
                        str(e)[:200],
                        fb_cfg.model,
                    )
                    fb_client = fb_cls(fb_cfg) if fb_cls is MockLLMClient else fb_cls(fb_cfg, timeout=timeout)
                    data = fb_client.chat(messages, **kwargs)
                    content = _extract(data)
                    meta = data.get("_meta", {})
                    meta.update(
                        {
                            "tier": "fallback",
                            "fallback": True,
                            "fallback_from": cfg.tier,
                            "fallback_model": fb_cfg.model,
                            "fallback_error": str(e)[:200],
                        }
                    )
                    data["_meta"] = meta
                    break
                except Exception as fe:
                    last_err = fe
                    logger.warning(
                        "llm_fallback_failed model=%s error=%.200s",
                        fb_cfg.model,
                        str(fe)[:200],
                    )
            else:
                raise last_err
        self._record_usage(data, content, prompt)
        meta = data.get("_meta", {})
        from backend.app.observability.cost import estimate_cost_cny, extract_usage_tokens, record_usage_safe

        p_tok, c_tok, total_tok = extract_usage_tokens(data, prompt, content)
        cost_cny = estimate_cost_cny(
            tier=str(meta.get("tier") or cfg.tier),
            total_tokens=total_tok,
            mock=bool(meta.get("mock")),
        )
        meta["prompt_tokens"] = p_tok
        meta["completion_tokens"] = c_tok
        meta["total_tokens"] = total_tok
        try:
            record_usage_safe(
                model=str(meta.get("model") or cfg.model),
                tier=str(meta.get("tier") or cfg.tier),
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                total_tokens=total_tok,
                cost_cny=cost_cny,
                latency_ms=int(meta["latency_ms"]) if meta.get("latency_ms") is not None else None,
                fallback=bool(meta.get("fallback")),
                mock=bool(meta.get("mock")),
            )
        except Exception as e:  # noqa: BLE001 用量落库异常不阻断模型返回
            logger.warning("llm_usage_safe_record_error: %s", str(e)[:150])
        return {"content": content, "meta": meta}

    def structured_complete(
        self,
        prompt: str,
        *,
        complexity: Complexity,
        sensitivity: Sensitivity,
        schema_hint: dict | None = None,
    ) -> dict:
        """带 JSON 约束的调用（Agent 结构化输出用）"""
        sys_prompt = "你是法律业务编排引擎的专家节点。严格输出 JSON，不得输出法律结论性承诺。"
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
