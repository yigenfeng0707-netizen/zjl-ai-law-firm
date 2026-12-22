"""16 Agent 注册表（SPEC 1.3.2：16 个生产级 Agent，缺一不可）"""

from __future__ import annotations

from backend.app.agents.base import BaseAgent
from backend.app.agents.case_ops import CaseOpsAgent
from backend.app.agents.conflict import ConflictAgent
from backend.app.agents.delivery import DeliveryAgent
from backend.app.agents.draft import DraftAgent
from backend.app.agents.fact import FactAgent
from backend.app.agents.finance import FinanceAgent
from backend.app.agents.governance import GovernanceAgent
from backend.app.agents.intake import IntakeAgent
from backend.app.agents.lawyer_desk import LawyerDeskAgent
from backend.app.agents.learning import LearningAgent
from backend.app.agents.ontology import OntologyAgent
from backend.app.agents.qa_gate import QAGateAgent
from backend.app.agents.red_team import RedTeamAgent
from backend.app.agents.research import ResearchAgent
from backend.app.agents.risk import RiskAgent
from backend.app.agents.triage import TriageAgent

# 节点名 → Agent 实例（编排图挂载入口）
AGENTS: dict[str, BaseAgent] = {
    "intake": IntakeAgent(),
    "conflict": ConflictAgent(),
    "triage": TriageAgent(),
    "fact": FactAgent(),
    "ontology": OntologyAgent(),
    "research": ResearchAgent(),
    "risk": RiskAgent(),
    "draft": DraftAgent(),
    "redteam": RedTeamAgent(),
    "qa_gate": QAGateAgent(),
    "lawyer_desk": LawyerDeskAgent(),
    "delivery": DeliveryAgent(),
    "case_ops": CaseOpsAgent(),
    "finance": FinanceAgent(),
    "learning": LearningAgent(),
    "governance": GovernanceAgent(),
}

AGENT_NAMES = list(AGENTS.keys())


def get_agent(node: str) -> BaseAgent:
    return AGENTS[node]
