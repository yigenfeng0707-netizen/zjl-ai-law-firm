"""DraftAgent —— 合规文书草稿生成（SPEC 1.3.2）

职责：
- 按文书类型从模板库取模板（模板版本化）
- LLM 填充模板字段（事实/请求/理由必须来自 Fact/Research 结果，禁止编造）
- 免责声明盖章（铁律①：AI 输出统一标注）

输出为草稿，必须经律师终审（铁律⑤），不得直接对外。
"""

from __future__ import annotations

from sqlalchemy import or_, select

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.disclaimer import stamp_disclaimer
from backend.app.models import DocTemplate

TEMPLATE_BY_TYPE = {
    "indictment": "TPL_INDICTMENT",
    "defense": "TPL_DEFENSE",
    "lawyer_letter": "TPL_LAWYER_LETTER",
    "urging_letter": "TPL_URGING_LETTER",
    "evidence_list": "TPL_EVIDENCE_LIST",
}


class DraftAgent(BaseAgent):
    name = "DraftAgent"
    description = "合规文书草稿生成"
    complexity = "mid"  # 文书草稿（SPEC 1.3.5 中端推理）
    sensitivity = "internal"
    timeout_seconds = 240

    def input_keys(self) -> list[str]:
        return [
            "case_id",
            "intake_result",
            "fact_result",
            "research_result",
            "risk_result",
            "doc_type",
            "redteam_rounds",
        ]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        doc_type = state.get("doc_type", "indictment")
        template_code = TEMPLATE_BY_TYPE.get(doc_type)
        if not template_code:
            raise ValueError(f"不支持的文书类型: {doc_type}")

        template = ctx.db.execute(
            select(DocTemplate).where(
                DocTemplate.code == template_code,
                or_(DocTemplate.status.is_(None), DocTemplate.status == "published"),
            )
        ).scalar_one_or_none()
        if not template:
            raise ValueError(f"模板缺失或未发布: {template_code}")

        intake = state.get("intake_result") or {}
        fact = state.get("fact_result") or {}
        research = state.get("research_result") or {}
        risk = state.get("risk_result") or {}

        # 填充素材只来自上游 Agent 结果（禁止编造事实）
        timeline = "\n".join(
            f"- {t.get('time', '时间待补')}：{t.get('event', '')}" for t in (fact.get("timeline") or [])[:20]
        )
        citations = "\n".join(
            f"- {c['chunk_text'][:120]}（溯源 {c['source_type']}:{c['source_id']}）"
            for c in (research.get("citations") or [])[:8]
        )
        risks = "\n".join(
            f"- [{r.get('severity')}] {r.get('name')}：{r.get('suggestion', '')[:100]}"
            for r in (risk.get("risks") or [])[:10]
        )

        filled = self.llm_complete(
            f"基于以下材料起草 {template.name}。严格使用模板结构，事实只能来自给定材料，"
            "不得编造任何事实、金额、日期；法条引用必须来自给定检索结果。\n\n"
            f"案由：{intake.get('case_type', '')}\n"
            f"当事人：{intake.get('parties', [])}\n"
            f"客户诉求：{intake.get('demands', [])}\n"
            f"事实时间轴：\n{timeline or '（无）'}\n\n"
            f"可用法条检索结果：\n{citations or '（无）'}\n\n"
            f"风险清单：\n{risks or '（无）'}\n\n"
            f"模板：\n{template.body}"
        )["content"]

        # 铁律①：免责声明统一盖章（文书输出强制盖章）
        stamped = stamp_disclaimer(filled, always=True)

        result = {
            "doc_type": doc_type,
            "template_code": template_code,
            "template_version": template.version,
            "content": stamped,
            "disclaimer": True,
            "done": True,
        }
        return {**mark_done(state, self.name), "draft_result": result}
