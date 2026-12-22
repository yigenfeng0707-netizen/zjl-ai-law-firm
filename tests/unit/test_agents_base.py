"""BaseAgent 基础设施单元测试（幂等/超时/重试/熔断/JSON 解析）"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit

from backend.app.agents.base import (
    AgentContext,
    AgentTimeoutError,
    BaseAgent,
    CircuitOpenError,
    CircuitBreaker,
    get_breaker,
)


class EchoAgent(BaseAgent):
    name = "EchoAgent"
    complexity = "low"

    def input_keys(self):
        return ["case_id", "x"]

    def __init__(self, fail_times: int = 0, sleep: float = 0):
        self.fail_times = fail_times
        self.sleep = sleep
        self.calls = 0

    def run(self, state, ctx):
        self.calls += 1
        if self.sleep:
            import time

            time.sleep(self.sleep)
        if self.calls <= self.fail_times:
            raise RuntimeError("transient boom")
        return {"echo": state.get("x"), "calls": self.calls}


@pytest.fixture
def ctx(db):
    return AgentContext(case_id="case_test", trace_id="trc_test", db=db)


class TestIdempotency:
    def test_replay_on_second_execute(self, db, ctx):
        agent = EchoAgent()
        s1 = agent.execute({"case_id": "case_test", "x": 1}, ctx)
        s2 = agent.execute({"case_id": "case_test", "x": 1}, ctx)
        assert s1["echo"] == s2["echo"] == 1
        assert agent.calls == 1  # 第二次直接重放，未重跑

    def test_different_input_not_replayed(self, db, ctx):
        agent = EchoAgent()
        a = agent.execute({"case_id": "case_test", "x": 1}, ctx)
        b = agent.execute({"case_id": "case_test", "x": 2}, ctx)
        assert agent.calls == 2
        assert a["echo"] != b["echo"]


class TestRetryAndTimeout:
    def test_transient_failure_retried(self, db, ctx):
        agent = EchoAgent(fail_times=1, )
        agent.retry_backoff = 0.01
        result = agent.execute({"case_id": "case_test", "x": 5}, ctx)
        assert result["echo"] == 5
        assert agent.calls == 2

    def test_timeout_raised(self, db, ctx):
        agent = EchoAgent(sleep=2.0)
        agent.timeout_seconds = 0.2
        with pytest.raises(AgentTimeoutError):
            agent.execute({"case_id": "case_test", "x": 1}, ctx)


class TestCircuitBreaker:
    def test_opens_after_threshold(self):
        cb = CircuitBreaker()
        for _ in range(4):
            cb.record_failure("X")
        cb.check("X")  # 未达阈值，放行
        cb.record_failure("X")
        with pytest.raises(CircuitOpenError):
            cb.check("X")

    def test_success_resets(self):
        cb = CircuitBreaker()
        for _ in range(5):
            cb.record_failure("X")
        cb.record_success()
        cb.check("X")

    def test_domain_error_no_retry_and_records_failure(self, db, ctx):
        from backend.app.core.utils import DomainError

        class DomainFailAgent(EchoAgent):
            def run(self, state, ctx):
                self.calls += 1
                raise DomainError("引用失效法条", code="CITATION_VIOLATION")

        agent = DomainFailAgent()
        agent.retry_backoff = 0.01
        with pytest.raises(DomainError):
            agent.execute({"case_id": "case_test", "x": 1}, ctx)
        assert agent.calls == 1  # 领域错误不重试


class TestJsonExtraction:
    def test_plain_json(self):
        assert BaseAgent._extract_json('{"a": 1}') == {"a": 1}

    def test_markdown_fenced(self):
        assert BaseAgent._extract_json('```json\n{"a": 2}\n```') == {"a": 2}

    def test_with_surrounding_text(self):
        assert BaseAgent._extract_json('结果如下：{"a": 3} 请查收') == {"a": 3}

    def test_invalid_raises(self):
        with pytest.raises(ValueError):
            BaseAgent._extract_json("完全没有 JSON")
