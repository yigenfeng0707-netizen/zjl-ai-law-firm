"""Agent 基础设施（SPEC 1.3.2 / 1.4.2）

BaseAgent 统一提供：
- 幂等执行：agent_runs 表唯一幂等键（case + agent + 输入哈希），重放直接取历史结果
- 超时控制：线程级超时（SPEC 1.4.2 任务超时）
- 重试策略：仅瞬态错误重试（网络/超时），领域错误（引用违规等）立即失败
- 熔断降级：连续失败达阈值 → 熔断打开 → 自动降级人工（SPEC 1.4.2 失败安全机制）
- 全链路审计：每次执行写入审计日志（agent_runs + audit_logs）

所有 16 个 Agent 必须继承 BaseAgent；禁止绕过 execute() 直接调用 run()。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.utils import DomainError, utcnow
from backend.app.models import AgentRun
from backend.app.security.circuit_breaker import CircuitBreaker, CircuitOpenError, get_breaker  # noqa: F401

logger = structlog.get_logger(__name__)

# 单次 Agent 执行内的 LLM 调用元数据（线程局部，避免单例 Agent 并发串扰）
_LLM_META = threading.local()


class AgentTimeoutError(DomainError):
    def __init__(self, agent_name: str, timeout: float):
        super().__init__(f"Agent {agent_name} 执行超时（>{timeout}s）", code="AGENT_TIMEOUT")


@dataclass
class AgentContext:
    """单次执行上下文"""

    case_id: str
    trace_id: str
    db: Session
    actor_id: str | None = None
    extras: dict = field(default_factory=dict)


class BaseAgent:
    """16 Agent 统一基类"""

    # 子类覆盖
    name: str = "BaseAgent"
    description: str = ""
    complexity: str = "mid"  # low/mid/high（模型路由档位）
    sensitivity: str = "internal"  # public/internal/secret（模型路由敏感度）
    timeout_seconds: float = 120.0
    max_retries: int = 2  # 仅瞬态错误
    retry_backoff: float = 1.0

    # ---- 子类实现 ----

    def run(self, state: dict, ctx: AgentContext) -> dict:
        """执行 Agent 业务逻辑，返回状态增量（合并进 LangGraph state）"""
        raise NotImplementedError

    # ---- 统一执行入口 ----

    def execute(self, state: dict, ctx: AgentContext) -> dict:
        """统一入口：注入 OTel span 与上下文 trace_id/case_id（OBS-01）"""
        from backend.app.observability.context import current_agent_name, current_case_id, current_trace_id
        from backend.app.observability.tracing import start_span

        tok_c = current_case_id.set(ctx.case_id)
        tok_t = current_trace_id.set(ctx.trace_id or "")
        tok_a = current_agent_name.set(self.name)
        try:
            with start_span(
                "agent.execute",
                {"agent.name": self.name, "case_id": ctx.case_id},
                trace_id=ctx.trace_id,
            ) as sp:
                try:
                    result = self._execute_inner(state, ctx)
                    sp.set_attribute("agent.outcome", "success")
                    return result
                except Exception as exc:
                    sp.set_attribute("agent.outcome", "failed")
                    raise exc
        finally:
            current_case_id.reset(tok_c)
            current_trace_id.reset(tok_t)
            current_agent_name.reset(tok_a)

    def _execute_inner(self, state: dict, ctx: AgentContext) -> dict:
        """幂等 + 超时 + 重试 + 熔断 + 审计的统一包装（禁止绕过）"""
        get_breaker(self.name).check(self.name)

        input_hash = self._input_hash(state)
        idem_key = hashlib.sha256(f"{ctx.case_id}::{self.name}::{input_hash}".encode()).hexdigest()

        # 幂等：命中成功记录直接重放（SPEC 1.4.2 全流程幂等）
        prior = ctx.db.execute(select(AgentRun).where(AgentRun.idempotency_key == idem_key)).scalar_one_or_none()
        if prior and prior.status == "success":
            logger.info("agent_idempotent_replay", agent=self.name, case_id=ctx.case_id)
            return json.loads(prior.result_json or "{}")

        run = AgentRun(
            case_id=ctx.case_id,
            agent_name=self.name,
            idempotency_key=idem_key,
            status="running",
            input_hash=input_hash,
        )
        ctx.db.add(run)
        ctx.db.commit()

        started = time.perf_counter()
        last_err: Exception | None = None
        ctx.extras["_llm_calls"] = []
        for attempt in range(self.max_retries + 1):
            try:
                updates = self._run_with_timeout(state, ctx)
                duration = int((time.perf_counter() - started) * 1000)
                run.status = "success"
                try:
                    from backend.app.metrics import AGENT_LATENCY, AGENT_RUNS

                    AGENT_RUNS.labels(self.name, "success").inc()
                    AGENT_LATENCY.labels(self.name).observe(duration / 1000)
                except Exception:  # noqa: BLE001, S110
                    pass
                run.result_json = json.dumps(updates, ensure_ascii=False, default=str)
                run.model_meta = self._model_meta_json(ctx)
                run.duration_ms = duration
                run.finished_at = utcnow()
                ctx.db.commit()
                get_breaker(self.name).record_success()
                return updates
            except CircuitOpenError:
                raise  # 熔断打开：直接上抛触发降级，不计入本 Agent 失败
            except AgentTimeoutError as e:
                last_err = e  # 超时：瞬态错误，退避重试
                logger.warning("agent_retry", agent=self.name, attempt=attempt, error="timeout")
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff * (2**attempt))
            except DomainError as e:
                # 领域错误（引用违规/涉密拦截等）：不重试，直接失败
                last_err = e
                break
            except Exception as e:  # 瞬态错误：退避重试
                last_err = e
                logger.warning("agent_retry", agent=self.name, attempt=attempt, error=str(e)[:200])
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff * (2**attempt))

        duration = int((time.perf_counter() - started) * 1000)
        run.status = "failed"
        run.error = str(last_err)[:2000] if last_err else "unknown"
        try:
            from backend.app.metrics import AGENT_LATENCY, AGENT_RUNS, CIRCUIT_OPEN

            AGENT_RUNS.labels(self.name, "failed").inc()
            AGENT_LATENCY.labels(self.name).observe(duration / 1000)
            CIRCUIT_OPEN.labels(self.name).set(1 if get_breaker(self.name).opened_at else 0)
        except Exception:  # noqa: BLE001, S110
            pass
        run.model_meta = self._model_meta_json(ctx)
        run.duration_ms = duration
        run.finished_at = utcnow()
        ctx.db.commit()
        get_breaker(self.name).record_failure(self.name)
        # 失败安全（SPEC 1.4.2）：抛给编排层 → 降级人工，禁止输出任何法律结论
        if isinstance(last_err, DomainError):
            raise last_err  # 保留原始领域错误类型（超时/引用违规等）
        raise DomainError(
            f"Agent {self.name} 执行失败: {last_err}",
            code="AGENT_FAILED",
            details={"agent": self.name, "case_id": ctx.case_id},
        )

    def _run_with_timeout(self, state: dict, ctx: AgentContext) -> dict:
        result: dict = {}
        error: list[Exception] = []
        ctx.extras.setdefault("_llm_calls", [])

        def target():
            _LLM_META.calls = ctx.extras["_llm_calls"]
            _LLM_META.role_prompt = ctx.extras.get("role_prompt")
            _LLM_META.role_prompt_id = ctx.extras.get("role_prompt_id")
            _LLM_META.role_prompt_version = ctx.extras.get("role_prompt_version")
            try:
                result.update(self.run(state, ctx) or {})
            except BaseException as e:  # noqa: BLE001 线程内捕获后转主线程
                error.append(e)
            finally:
                _LLM_META.calls = None
                _LLM_META.role_prompt = None
                _LLM_META.role_prompt_id = None
                _LLM_META.role_prompt_version = None

        import contextvars

        ctx_snapshot = contextvars.copy_context()
        t = threading.Thread(target=lambda: ctx_snapshot.run(target), daemon=True)
        t.start()
        t.join(self.timeout_seconds)
        if t.is_alive():
            raise AgentTimeoutError(self.name, self.timeout_seconds)
        if error:
            raise error[0]
        return result

    def _input_hash(self, state: dict) -> str:
        """输入哈希：只取与该 Agent 相关的键，保证同输入同哈希"""
        keys = self.input_keys()
        relevant = {k: state.get(k) for k in keys if k in state}
        payload = json.dumps(relevant, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode()).hexdigest()

    def input_keys(self) -> list[str]:
        """参与幂等哈希的状态键（子类覆盖）"""
        return ["case_id", "intake_result", "client_input"]

    # ---- 模型调用便捷入口 ----

    def _model_meta_json(self, ctx: AgentContext) -> str:
        """序列化本次执行的提示词版本与 LLM 调用元数据，写入 agent_runs.model_meta。"""
        from backend.app.agents.prompt_registry import get_prompt_meta

        meta = get_prompt_meta(self.name)
        calls = ctx.extras.get("_llm_calls") or []
        return json.dumps(
            {
                "prompt_id": meta.prompt_id if meta else None,
                "prompt_version": meta.version if meta else None,
                "role_prompt_id": ctx.extras.get("role_prompt_id"),
                "role_prompt_version": ctx.extras.get("role_prompt_version"),
                "llm_call_count": len(calls),
                "llm_calls": calls,
            },
            ensure_ascii=False,
            default=str,
        )

    def llm_complete(self, prompt: str, *, system: str | None = None) -> dict:
        from backend.app.agents.prompt_registry import get_prompt_meta
        from backend.app.core.config import get_settings
        from backend.app.security.prompt_guard import (
            SECURITY_SYSTEM_PROMPT,
            detect_prompt_injection,
        )
        from orchestrator.model_router import Complexity, Sensitivity, get_model_router

        prompt_meta = get_prompt_meta(self.name)
        if prompt_meta is None and get_settings().is_production:
            raise DomainError(
                f"Agent {self.name} 提示词未在 prompt_registry 登记，禁止在生产环境调用 LLM",
                code="PROMPT_VERSION_MISSING",
            )
        hits = detect_prompt_injection(prompt)
        if hits:
            logger.warning("prompt_injection_blocked", agent=self.name, patterns=hits)
            raise DomainError(
                f"检测到疑似提示注入指令（{','.join(hits)}），已阻断并转人工处理",
                code="PROMPT_INJECTION_DETECTED",
            )
        role_prompt = getattr(_LLM_META, "role_prompt", None)
        system_parts = [part for part in (system, role_prompt, SECURITY_SYSTEM_PROMPT) if part]
        guarded_system = "\n\n".join(system_parts)
        from backend.app.observability.tracing import start_span

        with start_span(
            "llm.complete",
            {"agent.name": self.name, "tier": self.complexity, "sensitivity": self.sensitivity},
        ) as sp:
            resp = get_model_router().complete(
                prompt,
                complexity=Complexity(self.complexity),
                sensitivity=Sensitivity(self.sensitivity),
                system=guarded_system,
            )
            resp_meta = resp.get("meta") or {}
            sp.set_attribute("llm.model", str(resp_meta.get("model") or ""))
            sp.set_attribute("llm.fallback", bool(resp_meta.get("fallback")))
            sp.set_attribute("llm.mock", bool(resp_meta.get("mock")))
        call_meta = {
            "prompt_id": prompt_meta.prompt_id if prompt_meta else None,
            "prompt_version": prompt_meta.version if prompt_meta else None,
            "role_prompt_id": getattr(_LLM_META, "role_prompt_id", None) if role_prompt else None,
            "role_prompt_version": getattr(_LLM_META, "role_prompt_version", None) if role_prompt else None,
            "model": resp_meta.get("model"),
            "tier": resp_meta.get("tier"),
            "latency_ms": resp_meta.get("latency_ms"),
            "prompt_tokens": resp_meta.get("prompt_tokens"),
            "completion_tokens": resp_meta.get("completion_tokens"),
            "total_tokens": resp_meta.get("total_tokens"),
            "fallback": bool(resp_meta.get("fallback")),
            "mock": bool(resp_meta.get("mock")),
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:32],
            "system_sha256": hashlib.sha256(guarded_system.encode("utf-8")).hexdigest()[:32],
        }
        calls = getattr(_LLM_META, "calls", None)
        if calls is not None:
            calls.append(call_meta)
        # 直接调用（未经过 execute 包装）也把 meta 附在返回中，便于调用方留痕
        resp["prompt_meta"] = call_meta
        return resp

    def llm_json(self, prompt: str, *, schema_hint: dict | None = None) -> dict:
        """结构化 JSON 输出（含解析失败重试一次）"""

        resp = self.llm_complete(
            prompt,
            system=(
                "你是法律业务编排引擎的专家节点。严格输出 JSON 对象，不得输出法律结论性承诺，"
                "不得输出 JSON 以外的任何内容。"
            ),
        )
        content = resp["content"]
        try:
            return self._extract_json(content)
        except ValueError:
            from backend.app.observability.cost import mark_last_usage_parse_error

            mark_last_usage_parse_error()
            resp = self.llm_complete(
                prompt + "\n\n注意：上一次输出不是合法 JSON。请严格只输出一个 JSON 对象。",
                system="严格输出 JSON 对象，不得包含任何其他文本。",
            )
            return self._extract_json(resp["content"])

    @staticmethod
    def _extract_json(content: str) -> dict:
        content = content.strip()
        # 剥离 markdown 代码围栏
        if content.startswith("```"):
            content = content.split("```")[1]
            if content.startswith("json"):
                content = content[4:]
        start, end = content.find("{"), content.rfind("}")
        if start == -1 or end == -1:
            raise ValueError("no JSON object found")
        data = json.loads(content[start : end + 1])
        if not isinstance(data, dict):
            raise ValueError("JSON output must be an object")
        return data

    def llm_json_optional(self, prompt: str, *, schema_hint: dict | None = None) -> dict | None:
        """结构化 LLM 输出（失败安全）：解析/调用失败返回 None 由调用方走确定性降级；
        提示注入等安全领域错误必须上抛阻断，不得降级绕过。"""
        try:
            return self.llm_json(prompt, schema_hint=schema_hint)
        except DomainError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("llm_json_degraded", agent=self.name, error=str(e)[:200])
            return None
