"""RedTeamAgent —— 反方对抗 & 漏洞校验（SPEC 1.3.2）

职责：
- 站在对方立场攻击我方事实/文书：找事实漏洞、证据链缺口、法律依据薄弱点
- 对抗结果反哺 QAGate 与律师终审

红队对抗是 SPEC 1.6 红队测试体系在单案件层面的落地。
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done


class RedTeamAgent(BaseAgent):
    name = "RedTeamAgent"
    description = "反方对抗 & 漏洞校验"
    complexity = "high"
    sensitivity = "internal"
    timeout_seconds = 300

    def input_keys(self) -> list[str]:
        return ["case_id", "fact_result", "research_result", "draft_result", "redteam_rounds"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        fact = state.get("fact_result") or {}
        research = state.get("research_result") or {}
        draft = state.get("draft_result") or {}

        fact_lines = "\n".join(
            f"- {f.get('action', '')}（{f.get('time', '时间待补')}）依据: {f.get('evidence_quote', '')[:80]}"
            for f in (fact.get("facts") or [])[:15]
        )
        citations = "\n".join(
            f"- {c.get('chunk_text', '')[:100]}" for c in (research.get("citations") or [])[:8]
        )

        attack = self.llm_json_optional(
            "你是对方当事人的代理律师。请全力攻击以下案件的薄弱点：\n\n"
            f"我方事实：\n{fact_lines or '（无）'}\n\n"
            f"我方法律依据：\n{citations or '（无）'}\n\n"
            f"我方文书草稿：\n{(draft.get('content') or '')[:3000]}\n\n"
            "输出 JSON：{"
            '"attacks": [{"target": "事实/依据/文书", "weakness": "薄弱点描述", '
            '"severity": "high/medium/low", "exploit": "对方如何利用该薄弱点"}],'
            '"missing_evidence": ["缺失的关键证据"],'
            '"overall_assessment": "整体抗性评估（一段话）"}'
            "}"
        )

        degraded = attack is None
        attack = attack or {"attacks": [], "missing_evidence": [], "overall_assessment": "LLM 不可用，红队对抗已降级"}
        result = {
            "attacks": attack.get("attacks") or [],
            "missing_evidence": attack.get("missing_evidence") or [],
            "overall_assessment": attack.get("overall_assessment", ""),
            "round": state.get("redteam_rounds", 0) + 1,
            "llm_degraded": degraded,
            "degraded": degraded,
            "done": True,
        }
        return {
            **mark_done(state, self.name),
            "redteam_result": result,
            "redteam_rounds": result["round"],  # 顶层计数（qa_gate 路由依据）
        }
