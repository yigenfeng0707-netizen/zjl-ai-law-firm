"""DeliveryAgent —— 终审后标准化交付（SPEC 1.3.2）

职责：
- 仅在律师终审 approved 后执行（铁律⑤：禁绕过律师终审交付）
- 生成交付记录（交付物清单 + 终审溯源）
- 免责声明随交付物固化（铁律①）

双重校验：gate_passed 必须为 True 且 lawyer action 必须为 approved，缺一不可。
"""

from __future__ import annotations

import hashlib

from sqlalchemy import select

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.core.utils import gen_id, utcnow
from backend.app.disclaimer import AI_EXPLICIT_LABEL, AI_IMPLICIT_METADATA
from backend.app.models import DocumentWorkspace


class DeliveryAgent(BaseAgent):
    name = "DeliveryAgent"
    description = "终审后标准化交付"
    complexity = "low"
    sensitivity = "secret"
    timeout_seconds = 60
    max_retries = 0

    def input_keys(self) -> list[str]:
        return ["case_id", "draft_result", "gate_result", "lawyer_result", "lawyer_decision"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        gate = state.get("gate_result") or {}
        lawyer = state.get("lawyer_result") or {}
        draft = state.get("draft_result") or {}
        decision = state.get("lawyer_decision") or {}

        # 铁律④：禁绕过质量门禁交付
        if not gate.get("passed"):
            raise ValueError(f"质量门禁未通过，禁止交付（failed: {gate.get('failed_gates')}）")
        # 铁律⑤：禁绕过律师终审交付
        if lawyer.get("action") != "approved":
            raise ValueError(f"律师未终审通过（action={lawyer.get('action')}），禁止交付")

        # 终稿哈希唯一真源：优先交付 /approve 锁定（或 doc_workbench 已终审）的 DocumentWorkspace 终稿
        locked_hash = decision.get("final_content_sha256") or ""
        doc_version_id = decision.get("final_version_id")
        ws = None
        ws_id = decision.get("workspace_id")
        if ws_id:
            candidate = ctx.db.get(DocumentWorkspace, ws_id)
            if candidate is not None and candidate.case_id == state["case_id"]:
                ws = candidate
        if ws is None:
            ws = (
                ctx.db.execute(
                    select(DocumentWorkspace)
                    .where(DocumentWorkspace.case_id == state["case_id"])
                    .order_by(DocumentWorkspace.updated_at.desc(), DocumentWorkspace.created_at.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )

        valid_ws = bool(
            ws is not None
            and ws.status == "finalized"
            and ws.final_content_sha256
            and ws.content_sha256 == ws.final_content_sha256
            and hashlib.sha256(ws.content.encode("utf-8")).hexdigest() == ws.content_sha256
        )
        content = draft.get("content", "")
        doc_type = draft.get("doc_type", "document")
        template_code = draft.get("template_code")
        content_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()

        if valid_ws:
            if locked_hash and ws.final_content_sha256 != locked_hash:
                raise ValueError("锁定终稿哈希与工作台终稿哈希不一致，禁止交付（防批A交B）")
            content = ws.content
            doc_type = ws.doc_type or doc_type
            content_sha256 = ws.final_content_sha256
            doc_version_id = ws.final_version_id or doc_version_id
        elif locked_hash:
            # 审批已绑定终稿哈希，但交付前工作稿被改稿/失效 → 拒绝交付，绝不回退旧草稿
            raise ValueError("审批锁定的终稿在工作台已失效或哈希变更，禁止交付")

        delivery_id = gen_id("dlv_")
        result = {
            "delivery_id": delivery_id,
            "case_id": state["case_id"],
            "workspace_id": ws.id if valid_ws else None,
            "doc_version_id": doc_version_id,
            "content_sha256": content_sha256,
            "items": [
                {
                    "type": doc_type,
                    "content": content,
                    "content_sha256": content_sha256,
                    "doc_version_id": doc_version_id,
                    "template_code": template_code,
                    "disclaimer": True,
                    "ai_label": AI_EXPLICIT_LABEL,
                    "ai_metadata": dict(AI_IMPLICIT_METADATA),
                },
            ],
            "reviewer_id": lawyer.get("reviewer_id"),
            "reviewer_comments": lawyer.get("comments", ""),
            "gate_passed": True,
            "ai_label": AI_EXPLICIT_LABEL,
            "ai_metadata": dict(AI_IMPLICIT_METADATA),
            "delivered_at": utcnow().isoformat(),
            "done": True,
        }
        from backend.app.audit.service import write_audit

        write_audit(
            ctx.db,
            trace_id=ctx.trace_id,
            actor_id=lawyer.get("reviewer_id"),
            action="DELIVERY_FINALIZED",
            resource_type="document_workspace" if valid_ws else "case",
            resource_id=ws.id if valid_ws else state["case_id"],
            detail={
                "delivery_id": delivery_id,
                "workspace_id": ws.id if valid_ws else None,
                "doc_version_id": doc_version_id,
                "content_sha256": content_sha256,
            },
        )
        return {**mark_done(state, self.name), "delivery_result": result}
