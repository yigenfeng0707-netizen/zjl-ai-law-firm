"""服务级熔断器（SPEC 1.4.2 / SEC-05）

- 状态存 Redis（多实例 / 多 worker 共享）：`zjl:cb:{name}:failures`、`zjl:cb:{name}:open_until`
- Redis 不可用时退回进程内状态（单实例仍可熔断）
- 被 Agent（每 Agent 一个）与外部数据源客户端（如 pkulaw）共用
"""

from __future__ import annotations

import threading
import time

import structlog

from backend.app.core.utils import DomainError

logger = structlog.get_logger(__name__)


class CircuitOpenError(DomainError):
    """熔断打开：该 Agent 近期连续失败，拒绝执行（触发降级人工）"""

    def __init__(self, agent_name: str):
        super().__init__(f"Agent {agent_name} 熔断打开，降级人工处理", code="AGENT_CIRCUIT_OPEN")


class CircuitBreaker:
    """每 Agent 一个熔断器：Redis 共享状态（多实例/多 worker 一致），Redis 不可用时退回进程内"""

    THRESHOLD = 5  # 连续失败阈值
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
        except Exception:  # noqa: BLE001, S110 Redis 异常退回本地状态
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
            except Exception:  # noqa: BLE001, S110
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
