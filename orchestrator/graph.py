"""LangGraph 生产级编排（SPEC 1.3.1 业务编排层 / 1.4.2 工程机制）

阶段二完整落地：
- 16 Agent 全状态机 + 条件路由（强制人工/利冲阻断/门禁重试/降级人工）
- PostgreSQL checkpoint 持久化（服务重启不丢任务）
- 律师终审 interrupt（铁律⑤：human-in-the-loop，未终审不交付）
- 失败安全：任一 Agent 异常 → 降级人工，禁止输出法律结论
- 幂等：AgentRun 表 + LangGraph checkpoint 双层保障
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from typing_extensions import TypedDict

from backend.app.agents import get_agent
from backend.app.agents.base import AgentContext, DomainError
from backend.app.core.config import get_settings

_saver: PostgresSaver | None = None
_saver_cm: Any = None  # 持有上下文管理器引用（GC 终结器会关闭底层连接）


def get_checkpointer() -> PostgresSaver:
    """创建 Postgres Checkpointer（LangGraph 状态持久化；进程级单例）

    langgraph-checkpoint-postgres 3.x 的 from_conn_string 为上下文管理器，
    应用/worker 进程生命周期内保持连接（setup 幂等，可重复调用）。
    """
    global _saver, _saver_cm
    if _saver is None:
        settings = get_settings()
        conn_string = (
            f"postgresql://{settings.postgres_user}:{settings.postgres_password}"
            f"@{settings.postgres_host}:{settings.postgres_port}/{settings.postgres_db}"
        )
        _saver_cm = PostgresSaver.from_conn_string(conn_string)
        _saver = _saver_cm.__enter__()
    return _saver


# ================= 图状态 =================


class CaseGraphState(TypedDict, total=False):
    """案件编排状态（对齐 16 Agent 流转）"""

    # 基础标识
    case_id: str
    trace_id: str
    client_id: str
    current_agent: str
    agents_done: list[str]
    # 输入
    client_input: dict
    intake_result: dict | None
    conflict_result: dict | None
    triage_result: dict | None
    fact_result: dict | None
    ontology_result: dict | None
    research_result: dict | None
    risk_result: dict | None
    draft_result: dict | None
    redteam_result: dict | None
    gate_result: dict | None
    lawyer_result: dict | None
    delivery_result: dict | None
    caseops_result: dict | None
    finance_result: dict | None
    learning_result: dict | None
    governance_result: dict | None
    # 流程控制
    doc_type: str
    force_manual: bool
    degraded_to_human: bool
    degrade_reason: str | None
    gate_passed: bool
    redteam_rounds: int
    lawyer_decision: dict | None
    errors: list[str]


def idempotency_key(thread_id: str, entry: str) -> str:
    """编排节点幂等键：thread + 节点入口"""
    return hashlib.sha256(f"{thread_id}::{entry}".encode()).hexdigest()


def run_with_resume(graph, state: CaseGraphState, thread_id: str) -> dict[str, Any]:
    """断点续跑执行器：同 thread_id 的执行自动恢复 checkpoint 状态"""
    config = {"configurable": {"thread_id": thread_id}}
    result = graph.invoke(state, config=config)
    return result


# ================= 节点工厂 =================


def _make_agent_node(node: str):
    """Agent 节点包装：独立 DB 会话 + 失败安全降级（SPEC 1.4.2）"""

    def _fn(state: CaseGraphState) -> dict:
        agent = get_agent(node)
        from backend.app.db.session import get_session_sync
        from backend.app.observability.context import current_case_id
        from backend.app.observability.tracing import start_span

        case_token = current_case_id.set(state.get("case_id", ""))
        db = get_session_sync()
        try:
            with start_span(
                f"langgraph.node.{node}",
                {"case_id": state.get("case_id", ""), "langgraph.node": node},
                trace_id=state.get("trace_id", ""),
            ):
                ctx = AgentContext(
                    case_id=state["case_id"],
                    trace_id=state.get("trace_id", ""),
                    db=db,
                )
                updates = agent.execute(state, ctx)
                if node == "qa_gate":
                    gate = updates.get("gate_result") or {}
                    if gate.get("passed") is False or updates.get("gate_passed") is False:
                        failed_codes = ",".join(gate.get("failed_gates") or [])[:120]
                        from backend.app.notify.service import notify_case_event

                        notify_case_event(
                            state["case_id"],
                            type="gate_failed",
                            title="案件质量门禁未通过",
                            body=f"未通过门禁项：{failed_codes or '见门禁报告'}，系统将重试或转人工处理。",
                            link_url=f"/cases/{state['case_id']}",
                            dedup_key=f"gate_failed:{state['case_id']}:{failed_codes}:{state.get('redteam_rounds', 0)}",
                            role_fallback=["lawyer", "managing_partner", "qa"],
                        )
                return updates
        except DomainError as e:
            # 失败安全：禁止输出任何法律结论，降级人工
            return {
                "degraded_to_human": True,
                "degrade_reason": str(e)[:500],
                "errors": [*state.get("errors", []), f"{node}:{e.code}"],
            }
        finally:
            db.close()
            current_case_id.reset(case_token)

    return _fn


def _lawyer_desk_node(state: CaseGraphState) -> dict:
    """律师终审节点（human-in-the-loop）：无决定时 interrupt 等待审批"""
    agent = get_agent("lawyer_desk")
    from backend.app.db.session import get_session_sync
    from backend.app.observability.tracing import start_span

    db = get_session_sync()
    try:
        with start_span(
            "langgraph.node.lawyer_desk",
            {"case_id": state.get("case_id", ""), "langgraph.node": "lawyer_desk"},
            trace_id=state.get("trace_id", ""),
        ):
            ctx = AgentContext(case_id=state["case_id"], trace_id=state.get("trace_id", ""), db=db)
            updates = agent.execute(state, ctx)
            # 首次执行产出审批包并 interrupt（铁律⑤：未终审不交付）
            if (updates.get("lawyer_result") or {}).get("awaiting_review"):
                decision = interrupt(
                    {
                        "type": "lawyer_review",
                        "case_id": state["case_id"],
                        "package": updates["lawyer_result"],
                    }
                )
                # 恢复：注入律师决定，重跑本节点完成审批记录
                state = {**state, "lawyer_decision": decision}
                updates = agent.execute(state, ctx)
            return updates
    finally:
        db.close()


# ================= 条件路由 =================


def _route_after_conflict(state: CaseGraphState) -> str:
    conflict = state.get("conflict_result") or {}
    if conflict.get("conflict_hit"):
        return "human_degrade"
    return "triage"


def _route_after_triage(state: CaseGraphState) -> str:
    triage = state.get("triage_result") or {}
    if triage.get("force_manual") or state.get("force_manual"):
        return "lawyer_desk"  # 强制人工业务：跳过自动化，直接人工（SPEC 1.2.2）
    return "fact"


def _route_after_qa(state: CaseGraphState) -> str:
    if state.get("degraded_to_human"):
        return "human_degrade"  # 链上任一 Agent 已降级，终止循环
    gate = state.get("gate_result") or {}
    if gate.get("passed"):
        return "lawyer_desk"
    rounds = state.get("redteam_rounds") or 0
    if rounds < 2:
        return "draft"  # 门禁未过 → 结合对抗结果重新起草（上限 2 轮）
    return "human_degrade"  # 两轮仍失败 → 降级人工


def _route_after_caseops(state: CaseGraphState) -> str:
    if (state.get("delivery_result") or {}).get("delivery_id"):
        return "finance"  # 已交付 → 核算/沉淀
    return "end"  # 降级/阻断 → 直接结束（case_ops 已标记 blocked）


def _route_after_lawyer(state: CaseGraphState) -> str:
    if state.get("force_manual"):
        return "case_ops"  # 强制人工业务：律师线下办理，系统仅记录（零自动化交付）
    lawyer = state.get("lawyer_result") or {}
    if lawyer.get("action") == "approved":
        return "delivery"
    return "human_degrade"  # 驳回或未决 → 人工


# ================= 生产主图 =================


def build_production_graph(checkpointer=None):
    """16 Agent 生产主图（SPEC 1.3.1 业务编排层）"""
    g = StateGraph(CaseGraphState)

    g.add_node("intake", _make_agent_node("intake"))
    g.add_node("conflict", _make_agent_node("conflict"))
    g.add_node("triage", _make_agent_node("triage"))
    g.add_node("fact", _make_agent_node("fact"))
    g.add_node("ontology", _make_agent_node("ontology"))
    g.add_node("research", _make_agent_node("research"))
    g.add_node("governance", _make_agent_node("governance"))
    g.add_node("risk", _make_agent_node("risk"))
    g.add_node("draft", _make_agent_node("draft"))
    g.add_node("redteam", _make_agent_node("redteam"))
    g.add_node("qa_gate", _make_agent_node("qa_gate"))
    g.add_node("lawyer_desk", _lawyer_desk_node)
    g.add_node("delivery", _make_agent_node("delivery"))
    g.add_node("case_ops", _make_agent_node("case_ops"))
    g.add_node("finance", _make_agent_node("finance"))
    g.add_node("learning", _make_agent_node("learning"))

    def _human_degrade(state: CaseGraphState) -> dict:
        return {
            "current_agent": "human_degrade",
            "degraded_to_human": True,
            "degrade_reason": state.get("degrade_reason") or "流程降级人工处理",
        }

    g.add_node("human_degrade", _human_degrade)

    # 主链
    g.add_edge(START, "intake")
    g.add_edge("intake", "conflict")
    g.add_conditional_edges("conflict", _route_after_conflict, {"triage": "triage", "human_degrade": "human_degrade"})
    g.add_conditional_edges("triage", _route_after_triage, {"fact": "fact", "lawyer_desk": "lawyer_desk"})
    g.add_edge("fact", "ontology")
    g.add_edge("ontology", "research")
    g.add_edge("research", "governance")
    g.add_edge("governance", "risk")
    g.add_edge("risk", "draft")
    g.add_edge("draft", "redteam")
    g.add_edge("redteam", "qa_gate")
    g.add_conditional_edges(
        "qa_gate",
        _route_after_qa,
        {
            "lawyer_desk": "lawyer_desk",
            "draft": "draft",
            "human_degrade": "human_degrade",
        },
    )
    g.add_conditional_edges(
        "lawyer_desk",
        _route_after_lawyer,
        {
            "delivery": "delivery",
            "case_ops": "case_ops",
            "human_degrade": "human_degrade",
        },
    )
    g.add_edge("delivery", "case_ops")
    g.add_conditional_edges("case_ops", _route_after_caseops, {"finance": "finance", "end": END})
    g.add_edge("finance", "learning")
    g.add_edge("learning", END)
    g.add_edge("human_degrade", "case_ops")

    return g.compile(checkpointer=checkpointer)


def get_compiled_graph(checkpointer=None) -> Any:
    """生产入口：Postgres 持久化 checkpoint"""
    if checkpointer is None:
        checkpointer = get_checkpointer()
        checkpointer.setup()
    return build_production_graph(checkpointer)


# ================= 最小验证图（阶段一遗留，单测用） =================


def build_demo_graph(llm_fn: Callable[[str], str] | None = None) -> Any:
    """intake → triage 两节点验证图，证明编排 + checkpoint 可用"""

    def intake_node(state: CaseGraphState) -> CaseGraphState:
        llm = llm_fn or _default_llm
        summary = llm(f"对以下需求做要点提取：{json.dumps(state.get('intake_result', {}), ensure_ascii=False)}")
        return {
            "current_agent": "intake",
            "agents_done": [*state.get("agents_done", []), "IntakeAgent"],
            "intake_result": {"summary": summary, "done": True},
        }

    def triage_node(state: CaseGraphState) -> CaseGraphState:
        llm = llm_fn or _default_llm
        level = llm(f"基于以下要点判定风险等级：{json.dumps(state.get('intake_result'), ensure_ascii=False)}")
        return {
            "current_agent": "triage",
            "agents_done": [*state.get("agents_done", []), "TriageAgent"],
            "triage_result": {"risk_level": level, "done": True},
        }

    graph = StateGraph(CaseGraphState)
    graph.add_node("intake", intake_node)
    graph.add_node("triage", triage_node)
    graph.add_edge(START, "intake")
    graph.add_edge("intake", "triage")
    graph.add_edge("triage", END)
    return graph.compile(checkpointer=_memory_checkpointer())


def _default_llm(prompt: str) -> str:
    from orchestrator.model_router import Complexity, Sensitivity, get_model_router

    return get_model_router().complete(prompt, complexity=Complexity.LOW, sensitivity=Sensitivity.INTERNAL)["content"]


class _MemoryCheckpointer:
    """SQLite 不可用时的内存兜底（单测环境）；生产一律 Postgres"""

    def __init__(self):
        from langgraph.checkpoint.memory import MemorySaver

        self.inner = MemorySaver()

    def setup(self):
        if hasattr(self.inner, "setup"):
            self.inner.setup()


def _memory_checkpointer():
    cp = _MemoryCheckpointer()
    cp.setup()
    return cp.inner
