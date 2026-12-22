"""LearningAgent —— 脱敏样本沉淀（SPEC 1.3.2）

职责：
- 将已交付案件的脱敏样本沉淀入库（供未来检索参照）
- 铁律⑥：样本必须彻底脱敏（身份证/手机号/姓名/账号），脱敏后才可入库
- 样本入 RAG（source_type=sample），检索层可复用

禁止：客户原始数据用于模型微调/公域训练（SPEC 1.5）——样本仅在本系统知识库内闭环。
"""

from __future__ import annotations

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.core.utils import gen_id
from backend.app.crypto.service import desensitize
from backend.app.knowledge.rag import KnowledgeRAG


class LearningAgent(BaseAgent):
    name = "LearningAgent"
    description = "脱敏样本沉淀"
    complexity = "low"
    sensitivity = "internal"  # 处理对象已脱敏
    timeout_seconds = 90
    max_retries = 0

    def input_keys(self) -> list[str]:
        return ["case_id", "delivery_result", "intake_result", "fact_result", "risk_result"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        delivery = state.get("delivery_result") or {}
        if not delivery.get("delivery_id"):
            # 未交付案件不沉淀（只沉淀终审交付样本）
            return {
                **mark_done(state, self.name),
                "learning_result": {"stored": False, "reason": "未终审交付，不沉淀", "done": True},
            }

        # 组装样本并彻底脱敏
        intake = state.get("intake_result") or {}
        fact = state.get("fact_result") or {}
        risk = state.get("risk_result") or {}
        raw_sample = (
            f"案由：{intake.get('case_type', '')}\n"
            f"事实摘要：{intake.get('summary', '')[:500]}\n"
            f"风险类型：{[r.get('name') for r in (risk.get('risks') or [])[:5]]}\n"
            f"交付文书类型：{delivery.get('items', [{}])[0].get('type', '')}"
        )
        sanitized = desensitize(raw_sample)
        if not sanitized:
            return {
                **mark_done(state, self.name),
                "learning_result": {"stored": False, "reason": "脱敏后为空", "done": True},
            }

        # 入 RAG 知识库（source_id = 案件维度样本 ID）
        sample_id = gen_id("sample_")
        rag = KnowledgeRAG(ctx.db)
        rag.upsert_chunk(source_type="sample", source_id=sample_id, chunk_text=sanitized)

        result = {
            "stored": True,
            "sample_id": sample_id,
            "sanitized_length": len(sanitized),
            "note": "样本仅在本系统知识库闭环，禁止用于公域训练（SPEC 1.5）",
            "done": True,
        }
        return {**mark_done(state, self.name), "learning_result": result}
