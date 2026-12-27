"""ConflictAgent —— 利益冲突检索 & 拦截（SPEC 1.3.2）

职责：
- 对方当事人是否为本所现有客户（利冲）
- 承办成员是否与对方存在关联（同一案件对抗角色）
- 命中冲突 → 案件直接阻断（conflict_hit），禁止进入后续自动化流程

确定性逻辑（不依赖 LLM）；客户名称涉密加密，解密后在应用层比对，禁止密文出库。
"""

from __future__ import annotations

from sqlalchemy import select

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.crypto.service import decrypt_field
from backend.app.models import Case, CaseMember, Client, User


class ConflictAgent(BaseAgent):
    name = "ConflictAgent"
    description = "利益冲突检索 & 拦截"
    complexity = "low"  # 纯 DB 检索（SPEC 1.3.5 低复杂度）
    sensitivity = "secret"  # 涉及客户身份比对
    timeout_seconds = 60
    max_retries = 0

    def input_keys(self) -> list[str]:
        return ["case_id", "intake_result"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        intake = state.get("intake_result") or {}
        opposing = (intake.get("opposing_party") or "").strip()
        conflicts: list[dict] = []

        # 1) 对方当事人 = 本所现有客户 → 利益冲突
        if opposing:
            for client in ctx.db.execute(select(Client)).scalars():
                name = decrypt_field(client.name_encrypted)
                if name and (name in opposing or opposing in name):
                    conflicts.append(
                        {
                            "type": "opposing_is_client",
                            "detail": f"对方当事人在本所客户库中命中（客户 {client.id}）",
                        }
                    )

        # 2) 同一律师在对抗双方案件中的角色冲突
        case = ctx.db.get(Case, state["case_id"])
        if case:
            member_user_ids = [
                m.user_id for m in ctx.db.execute(select(CaseMember).where(CaseMember.case_id == case.id)).scalars()
            ]
            for uid in member_user_ids:
                user = ctx.db.get(User, uid)
                if user and opposing and (user.username in opposing):
                    conflicts.append(
                        {
                            "type": "member_conflict",
                            "detail": f"案件成员 {user.username} 与对方当事人名称关联",
                        }
                    )

        result = {
            "conflict_hit": bool(conflicts),
            "conflicts": conflicts,
            "checked_opposing": opposing,
            "done": True,
        }
        return {**mark_done(state, self.name), "conflict_result": result}
