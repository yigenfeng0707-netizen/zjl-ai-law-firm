"""ResearchAgent —— 法规检索 & 时效核验 & 溯源（SPEC 1.3.4）

职责：
- 基于 RAG 检索生效法规/判例（检索层硬过滤失效内容，铁律②）
- 生成带溯源的检索报告：每条结论绑定唯一 source_id（铁律③）
- 输出引用列表供 QAGate 逐条核验（法条引用准确率 100% 的数据基础）

检索失败/知识库不可用 → 失败安全降级人工，禁止无依据输出（SPEC 1.4.2）。
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.knowledge.law_library import LawLibrary
from backend.app.knowledge.rag import KnowledgeRAG


class ResearchAgent(BaseAgent):
    name = "ResearchAgent"
    description = "法规检索 & 时效核验 & 溯源"
    complexity = "mid"
    sensitivity = "internal"
    timeout_seconds = 120

    def input_keys(self) -> list[str]:
        return ["case_id", "intake_result", "fact_result", "ontology_result"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        intake = state.get("intake_result") or {}
        fact = state.get("fact_result") or {}
        ontology = state.get("ontology_result") or {}

        # 检索查询：案由 + 关键事实 + 本体映射术语
        query_parts = [intake.get("case_type", ""), intake.get("summary", "")[:300]]
        for f in (fact.get("facts") or [])[:5]:
            query_parts.append(f.get("action", ""))
        for term in list((ontology.get("mapped") or {}).keys())[:5]:
            query_parts.append(term)
        query = " ".join(p for p in query_parts if p).strip()
        if not query:
            query = state.get("client_input", {}).get("description", "")[:300]

        rag = KnowledgeRAG(ctx.db)
        hits = rag.search(query, source_types=["law", "precedent"], top_k=8)
        if not hits:
            # 失败安全：检索无结果 → 降级人工（禁止无依据推理）
            return {
                **mark_done(state, self.name),
                "research_result": {"citations": [], "report": "", "empty": True, "done": True},
                "degraded_to_human": True,
                "degrade_reason": "法规检索无结果，降级人工检索",
            }

        # 逐条生成带溯源的检索摘要（LLM 仅做摘要组织，事实与引用以检索结果为准）
        provenance_lines = [
            f"[{i}] {h.chunk_text[:200]}（溯源: {h.source_type}:{h.source_id}）"
            for i, h in enumerate(hits, 1)
        ]
        summary = self.llm_complete(
            "基于以下检索结果，生成案件法律检索报告（分点陈述）。\n"
            "严格要求：每个论点后必须标注 [n] 溯源编号；不得引入检索结果之外的依据；"
            "不得输出胜诉承诺。\n\n检索结果：\n" + "\n".join(provenance_lines)
        )["content"]

        # 二次时效核验（铁律②）：对摘要中出现的全部法条引用再核验一遍
        lib = LawLibrary(ctx.db)
        _, violations = lib.verify_text_citations(summary)

        result = {
            "citations": [h.to_dict() for h in hits],
            "report": summary,
            "citation_violations": [
                {"law": c.law_name, "article": c.article_no, "reason": c.reason} for c in violations
            ],
            "empty": False,
            "done": True,
        }
        return {**mark_done(state, self.name), "research_result": result}
