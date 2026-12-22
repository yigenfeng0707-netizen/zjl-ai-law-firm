"""LangGraph 编排骨架单元测试（SPEC 1.4.2：状态持久化、断点续跑）"""

import pytest

pytestmark = pytest.mark.unit

from orchestrator.graph import CaseGraphState, build_demo_graph, run_with_resume  # noqa: E402


def _llm(prompt: str) -> str:
    return f"已分析({len(prompt)}字)"


class TestDemoGraph:
    def test_full_run(self):
        graph = build_demo_graph(llm_fn=_llm)
        result = run_with_resume(
            graph,
            CaseGraphState(case_id="case_1", trace_id="trc_1", agents_done=[]),
            thread_id="thread-1",
        )
        assert "IntakeAgent" in result["agents_done"]
        assert "TriageAgent" in result["agents_done"]
        assert result["intake_result"]["done"] is True

    def test_resume_after_node_failure(self):
        """中断恢复：triage 首次失败，重试时从 checkpoint 恢复（intake 不重跑）"""
        triage_calls = {"n": 0}

        def flaky_llm(prompt: str) -> str:
            if "风险等级" in prompt:
                triage_calls["n"] += 1
                if triage_calls["n"] == 1:
                    raise RuntimeError("模拟模型超时")
            return "medium"

        graph = build_demo_graph(llm_fn=flaky_llm)
        with pytest.raises(RuntimeError):
            run_with_resume(graph, CaseGraphState(case_id="case_r", trace_id="trc_r", agents_done=[]), thread_id="thread-resume")
        # 重试：中断处恢复，intake 节点不得重复执行
        result = run_with_resume(
            graph,
            CaseGraphState(case_id="case_r", trace_id="trc_r", agents_done=[]),
            thread_id="thread-resume",
        )
        assert result["agents_done"] == ["IntakeAgent", "TriageAgent"]
        assert triage_calls["n"] == 2  # 失败 1 次 + 恢复后 1 次

    def test_state_isolation_between_threads(self):
        graph = build_demo_graph(llm_fn=_llm)
        a = run_with_resume(graph, CaseGraphState(case_id="case_a", trace_id="t_a"), thread_id="thread-a")
        b = run_with_resume(graph, CaseGraphState(case_id="case_b", trace_id="t_b"), thread_id="thread-b")
        assert a["intake_result"] is not None
        assert b["intake_result"] is not None
