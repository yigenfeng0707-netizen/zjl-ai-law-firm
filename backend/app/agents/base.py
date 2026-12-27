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
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.utils import DomainError, gen_id, utcnow
from backend.app.models import AgentRun

logger = structlog.get_logger(__name__)


class CircuitOpenError(DomainError):
    """熔断打开：该 Agent 近期连续失败，拒绝执行（触发降级人工）"""

    def __init__(self, agent_name: str):
        super().__init__(f"Agent {agent_name} 熔断打开，降级人工处理", code="AGENT_CIRCUIT_OPEN")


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


class CircuitBreaker:
    """每 Agent 一个熔断器：Redis 共享状态（多实例/多 worker 一致），Redis 不可用时退回进程内"""

    THRESHOLD = 5           # 连续失败阈值
    COOLDOWN_SECONDS = 300  # 熔断冷却（半开）

    def __init__(self):
        self.failures = 0
        self.opened_at: float | None = None
        self._lock = threading.Lock()
        self._agent: str | None = None

    @staticmethod
    def _k(agent_name: str) -> tuple[str, str]:
        return f"zjl:cb:{agent_name}:failures", f"zjl:cb:{agent_name}:open_until"

    def check(self, agent_name: str) -> None:
        self._agent = agent_name
        # 1) 共享 Redis 状态
        try:
            from backend.app.security.redis_client import get_redis

            r = get_redis()
            k_fail, k_open = self._k(agent_name)
            open_until = float(r.get(k_open) or 0)
            if open_until > time.time():
                raise CircuitOpenError(agent_name)
            if open_until:
                r.delete(k_open, k_fail)  # 冷却结束：半开放行一次试探
        except CircuitOpenError:
            raise
        except Exception:  # noqa: BLE001 Redis 异常退回本地状态
            pass
        # 2) 本地兜底状态
        with self._lock:
            if self.opened_at is None:
                return
            if time.time() - self.opened_at > self.COOLDOWN_SECONDS:
                logger.info("circuit_half_open", agent=agent_name)
                self.opened_at = None
                self.failures = 0
                return
            raise CircuitOpenError(agent_name)

    def record_success(self) -> None:
        agent = self._agent
        with self._lock:
            self.failures = 0
            self.opened_at = None
        if agent:
            try:
                from backend.app.security.redis_client import get_redis

                r = get_redis()
                k_fail, k_open = self._k(agent)
                r.delete(k_fail, k_open)
            except Exception:  # noqa: BLE001
                pass

    def record_failure(self, agent_name: str) -> None:
        self._agent = agent_name
        with self._lock:
            self.failures += 1
            local_open = self.failures >= self.THRESHOLD
            if local_open:
                self.opened_at = time.time()
        try:
            from backend.app.security.redis_client import get_redis

            r = get_redis()
            k_fail, k_open = self._k(agent_name)
            n = r.incr(k_fail)
            r.expire(k_fail, self.COOLDOWN_SECONDS * 2)
            if int(n) >= self.THRESHOLD:
                r.set(k_open, time.time() + self.COOLDOWN_SECONDS, ex=self.COOLDOWN_SECONDS)
                logger.error("circuit_opened", agent=agent_name, failures=int(n))
        except Exception:  # noqa: BLE001
            if local_open:
                logger.error("circuit_opened", agent=agent_name, failures=self.failures)


_breakers: dict[str, CircuitBreaker] = {}
_breakers_lock = threading.Lock()


def get_breaker(agent_name: str) -> CircuitBreaker:
    with _breakers_lock:
        if agent_name not in _breakers:
            _breakers[agent_name] = CircuitBreaker()
        return _breakers[agent_name]


class BaseAgent:
    """16 Agent 统一基类"""

    # 子类覆盖
    name: str = "BaseAgent"
    description: str = ""
    complexity: str = "mid"        # low/mid/high（模型路由档位）
    sensitivity: str = "internal"  # public/internal/secret（模型路由敏感度）
    timeout_seconds: float = 120.0
    max_retries: int = 2           # 仅瞬态错误
    retry_backoff: float = 1.0

    # ---- 子类实现 ----

    def run(self, state: dict, ctx: AgentContext) -> dict:
        """执行 Agent 业务逻辑，返回状态增量（合并进 LangGraph state）"""
        raise NotImplementedError

    # ---- 统一执行入口 ----

    def execute(self, state: dict, ctx: AgentContext) -> dict:
        """幂等 + 超时 + 重试 + 熔断 + 审计的统一包装（禁止绕过）"""
        get_breaker(self.name).check(self.name)

        input_hash = self._input_hash(state)
        idem_key = hashlib.sha256(f"{ctx.case_id}::{self.name}::{input_hash}".encode()).hexdigest()

        # 幂等：命中成功记录直接重放（SPEC 1.4.2 全流程幂等）
        prior = ctx.db.execute(
            select(AgentRun).where(AgentRun.idempotency_key == idem_key)
        ).scalar_one_or_none()
        if prior and prior.status == "success":
            logger.info("agent_idempotent_replay", agent=self.name, case_id=ctx.case_id)
            return json.loads(prior.result_json or "{}")

        run = AgentRun(
            case_id=ctx.case_id, agent_name=self.name, idempotency_key=idem_key,
            status="running", input_hash=input_hash,
        )
        ctx.db.add(run)
        ctx.db.commit()

        started = time.perf_counter()
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                updates = self._run_with_timeout(state, ctx)
                duration = int((time.perf_counter() - started) * 1000)
                run.status = "success"
                try:
                    from backend.app.metrics import AGENT_LATENCY, AGENT_RUNS

                    AGENT_RUNS.labels(self.name, "success").inc()
                    AGENT_LATENCY.labels(self.name).observe(duration / 1000)
                except Exception:  # noqa: BLE001
                    pass
                run.result_json = json.dumps(updates, ensure_ascii=False, default=str)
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
                    time.sleep(self.retry_backoff * (2 ** attempt))
            except DomainError as e:
                # 领域错误（引用违规/涉密拦截等）：不重试，直接失败
                last_err = e
                break
            except Exception as e:  # 瞬态错误：退避重试
                last_err = e
                logger.warning("agent_retry", agent=self.name, attempt=attempt, error=str(e)[:200])
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff * (2 ** attempt))

        duration = int((time.perf_counter() - started) * 1000)
        run.status = "failed"
        run.error = str(last_err)[:2000] if last_err else "unknown"
        try:
            from backend.app.metrics import AGENT_LATENCY, AGENT_RUNS, CIRCUIT_OPEN

            AGENT_RUNS.labels(self.name, "failed").inc()
            AGENT_LATENCY.labels(self.name).observe(duration / 1000)
            CIRCUIT_OPEN.labels(self.name).set(1 if get_breaker(self.name).opened_at else 0)
        except Exception:  # noqa: BLE001
            pass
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

        def target():
            try:
                result.update(self.run(state, ctx) or {})
            except BaseException as e:  # noqa: BLE001 线程内捕获后转主线程
                error.append(e)

        t = threading.Thread(target=target, daemon=True)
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

    def llm_complete(self, prompt: str, *, system: str | None = None) -> dict:
        from orchestrator.model_router import Complexity, Sensitivity, get_model_router

        from backend.app.security.prompt_guard import (
            SECURITY_SYSTEM_PROMPT,
            detect_prompt_injection,
        )

        hits = detect_prompt_injection(prompt)
        if hits:
            logger.warning("prompt_injection_blocked", agent=self.name, patterns=hits)
            raise DomainError(
                f"检测到疑似提示注入指令（{','.join(hits)}），已阻断并转人工处理",
                code="PROMPT_INJECTION_DETECTED",
            )
        guarded_system = f"{system}\n\n{SECURITY_SYSTEM_PROMPT}" if system else SECURITY_SYSTEM_PROMPT
        return get_model_router().complete(
            prompt,
            complexity=Complexity(self.complexity),
            sensitivity=Sensitivity(self.sensitivity),
            system=guarded_system,
        )

    def llm_json(self, prompt: str, *, schema_hint: dict | None = None) -> dict:
        """结构化 JSON 输出（含解析失败重试一次）"""
        import json as _json

        resp = self.llm_complete(prompt, system=(
            "你是法律业务编排引擎的专家节点。严格输出 JSON 对象，不得输出法律结论性承诺，"
            "不得输出 JSON 以外的任何内容。"
        ))
        content = resp["content"]
        try:
            return self._extract_json(content)
        except ValueError:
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
