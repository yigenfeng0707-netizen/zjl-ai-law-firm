"""FactAgent —— 事实抽取 & 时间轴 & 矛盾校验（SPEC 1.3.2）

职责：
- 从委托描述/材料中抽取结构化事实（当事人、时间、行为、结果）
- 生成事实时间轴（按时间排序）
- 矛盾校验：互相冲突的事实陈述标记 contradiction（QAGate 依据）

一致性硬指标（SPEC 1.2.3）：事实抽取与原始材料一致性 100% —— 抽取结果必须逐条绑定原文出处。
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done


class FactAgent(BaseAgent):
    name = "FactAgent"
    description = "事实抽取 & 时间轴 & 矛盾校验"
    complexity = "mid"
    sensitivity = "internal"
    timeout_seconds = 240

    def input_keys(self) -> list[str]:
        return ["case_id", "intake_result", "client_input"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        intake = state.get("intake_result") or {}
        raw_text = state.get("client_input", {}).get("description", "") + "\n" + intake.get("summary", "")

        extracted = self.llm_json_optional(
            "从以下案件材料中抽取结构化事实。每条事实必须绑定原文出处（evidence_quote 为原文片段，"
            "禁止改写原文），并标注事实来源。\n\n"
            f"案件材料：{raw_text[:6000]}\n\n"
            "输出 JSON：{"
            '"facts": [{"id": "F1", "subject": "主体", "action": "行为", "time": "时间或null", '
            '"evidence_quote": "原文片段", "source": "委托描述/材料"}],'
            '"timeline": [{"time": "时间", "event": "事件", "fact_id": "F1"}],'
            '"contradictions": [{"fact_ids": ["F1","F2"], "description": "矛盾描述"}]'
            "}"
        )

        degraded = extracted is None
        if degraded:
            # 失败安全降级：按句切分原文，逐句作为有出处事实（不生成结论）
            import re as _re

            sents = [x.strip() for x in _re.split(r"[。；;\n]", raw_text) if len(x.strip()) >= 4][:10]
            extracted = {
                "facts": [
                    {
                        "id": f"F{i + 1}",
                        "subject": "",
                        "action": x,
                        "time": None,
                        "evidence_quote": x,
                        "source": "委托描述",
                    }
                    for i, x in enumerate(sents)
                ],
                "timeline": [],
                "contradictions": [],
            }

        facts = extracted.get("facts") or []
        # 一致性硬校验：无原文出处的事实一律剔除（SPEC 1.2.3 一致性 100%）
        grounded = [f for f in facts if f.get("evidence_quote")]
        ungrounded = [f.get("id") for f in facts if not f.get("evidence_quote")]

        result = {
            "facts": grounded,
            "timeline": extracted.get("timeline") or [],
            "contradictions": extracted.get("contradictions") or [],
            "ungrounded_facts_removed": ungrounded,
            "fact_count": len(grounded),
            "llm_degraded": degraded,
            "done": True,
        }
        return {**mark_done(state, self.name), "fact_result": result}
