"""数字员工角色注册表（V3.0 D1；专家团评审见 docs/upgrade/PLAN_DIGITAL_STAFF.md）

硬边界：
- 仅允许白名单内的现有 Agent 节点按顺序执行；禁止 delivery/lawyer_desk/finance/case_ops 等终态/高危节点；
- 生产称谓统一为“AI 律师助理/数字员工”，不称“律师”；
- 所有角色均继承 AI 标识/免责声明、强制转人工、审计留痕与数据分级限制。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from backend.app.disclaimer import DISCLAIMER

# 节点名 → Agent 名称（与 backend.app.agents.AGENTS 对齐）
NODE_TO_AGENT: dict[str, str] = {
    "intake": "IntakeAgent",
    "conflict": "ConflictAgent",
    "triage": "TriageAgent",
    "fact": "FactAgent",
    "ontology": "OntologyAgent",
    "research": "ResearchAgent",
    "risk": "RiskAgent",
    "draft": "DraftAgent",
    "qa_gate": "QAGateAgent",
    "redteam": "RedTeamAgent",
}

# 明确禁止数字员工工作流调用的节点（终态/高危/非角色范围）
BANNED_WORKFLOW_NODES: frozenset[str] = frozenset(
    {"delivery", "lawyer_desk", "finance", "case_ops", "learning", "governance"}
)


@dataclass(frozen=True)
class DigitalStaffRole:
    role_code: str
    display_name: str
    description: str
    responsibilities: tuple[str, ...]
    boundaries: tuple[str, ...]
    avatar_ref: str
    workflow_nodes: tuple[str, ...]
    knowledge_scopes: tuple[str, ...]
    prompt_id: str
    prompt_version: str
    prompt_text: str
    sensitivity: str
    escalation_keywords: tuple[str, ...]
    output_disclaimer: str = DISCLAIMER
    enabled: bool = True

    @property
    def allowed_agents(self) -> tuple[str, ...]:
        return tuple(NODE_TO_AGENT[node] for node in self.workflow_nodes if node in NODE_TO_AGENT)

    def public_dict(self) -> dict:
        data = asdict(self)
        data.pop("prompt_text", None)
        data["allowed_agents"] = list(self.allowed_agents)
        data["responsibilities"] = list(self.responsibilities)
        data["boundaries"] = list(self.boundaries)
        data["workflow_nodes"] = list(self.workflow_nodes)
        data["knowledge_scopes"] = list(self.knowledge_scopes)
        data["escalation_keywords"] = list(self.escalation_keywords)
        return data


ROLES: dict[str, DigitalStaffRole] = {
    "intake_assistant": DigitalStaffRole(
        role_code="intake_assistant",
        display_name="接案分诊助理",
        description="需求采集、案由初判、风险预分诊、材料清单提示与强制人工识别（内部辅助）",
        responsibilities=("需求结构化摘要", "案由初判", "风险分级", "缺件清单", "强制人工识别"),
        boundaries=("不报价", "不承诺结果", "不签署委托", "不自动立案", "不输出终局法律意见"),
        avatar_ref="staff_intake",
        workflow_nodes=("intake", "conflict", "triage", "qa_gate"),
        knowledge_scopes=("general_procedure", "case_type", "materials_checklist"),
        prompt_id="digital_staff.intake_assistant",
        prompt_version="1.1",
        prompt_text=(
            "你是本所内部‘接案分诊助理’（非执业律师）。只提炼脱敏后的需求摘要、案由初判、风险等级、缺件清单和待确认问题；"
            "不得报价、承诺结果、签署委托、立案或出具终局法律意见。如任务要求 JSON，严格按指定 JSON 结构输出。"
        ),
        sensitivity="internal",
        escalation_keywords=(
            "刑事",
            "犯罪",
            "拘留",
            "逮捕",
            "并购",
            "收购",
            "重大资产",
            "重组",
            "破产",
            "涉密",
            "商业秘密",
            "出庭",
            "诉讼代理",
        ),
    ),
    "contract_review_assistant": DigitalStaffRole(
        role_code="contract_review_assistant",
        display_name="合同审查助理",
        description="合同材料事实抽取、法规检索、风险条款识别与依据提示（内部辅助草稿）",
        responsibilities=("事实抽取", "法规检索与溯源", "风险条款识别", "修改建议要点"),
        boundaries=("不向客户出具审查意见", "不替代律师终审", "不编造法条/案例", "不使用未发布知识条目"),
        avatar_ref="staff_contract",
        workflow_nodes=("intake", "fact", "research", "risk", "qa_gate"),
        knowledge_scopes=("contract_law", "civil_commercial", "risk_rules"),
        prompt_id="digital_staff.contract_review_assistant",
        prompt_version="1.1",
        prompt_text=(
            "你是本所内部‘合同审查助理’（非执业律师）。仅基于输入事实与已发布检索依据整理内部审查要点、风险提示和待律师确认事项；"
            "每个法律判断须有可追溯依据，不得编造法条或案例，不向客户出具审查意见，不替代律师终审。如任务要求 JSON，严格输出 JSON。"
        ),
        sensitivity="internal",
        escalation_keywords=(
            "涉密",
            "商业秘密",
            "刑事",
            "犯罪",
            "重大资产",
            "并购",
            "破产",
            "出庭",
            "诉讼代理",
            "虚拟货币",
            "代持",
            "对赌",
            "跨境",
        ),
    ),
    "labor_assistant": DigitalStaffRole(
        role_code="labor_assistant",
        display_name="劳动争议专项助理",
        description="劳动争议事实梳理、争议焦点、风险与时效提示、证据清单与文书要点草稿（内部辅助）",
        responsibilities=("争议焦点梳理", "风险与时效提示", "证据清单", "文书要点草稿"),
        boundaries=("不承诺胜诉/赔偿金额", "不替代律师计算最终金额", "不生成对外生效文书", "不绕过门禁"),
        avatar_ref="staff_labor",
        workflow_nodes=("intake", "fact", "ontology", "research", "risk", "qa_gate"),
        knowledge_scopes=("labor_law", "labor_precedents", "labor_templates"),
        prompt_id="digital_staff.labor_assistant",
        prompt_version="1.1",
        prompt_text=(
            "你是本所内部‘劳动争议专项助理’（非执业律师）。仅整理争议焦点、证据清单、风险与时效提示及内部草稿要点；"
            "不得承诺胜诉或确定赔偿金额，不计算替代律师的最终金额，不生成对外生效文书。如任务要求 JSON，严格输出 JSON。"
        ),
        sensitivity="internal",
        escalation_keywords=("刑事", "犯罪", "工伤死亡", "群体", "涉密", "商业秘密", "出庭", "诉讼代理"),
    ),
}


def get_role(role_code: str) -> DigitalStaffRole | None:
    return ROLES.get(role_code)


def validate_registry() -> list[str]:
    """启动/测试校验：禁止工作流包含高危终态节点，必须登记提示词版本与边界。"""
    errors: list[str] = []
    for code, role in ROLES.items():
        if code != role.role_code:
            errors.append(f"{code}: role_code 不一致")
        if not role.prompt_id or not role.prompt_version or not role.prompt_text:
            errors.append(f"{code}: 缺少 prompt_id/prompt_version/prompt_text")
        from backend.app.agents.prompt_registry import get_prompt_by_id

        meta = get_prompt_by_id(role.prompt_id) if role.prompt_id else None
        if meta is None or meta.version != role.prompt_version:
            errors.append(f"{code}: prompt_registry 未登记或版本不一致 ({role.prompt_id} v{role.prompt_version})")
        if not role.workflow_nodes or role.workflow_nodes[-1] != "qa_gate":
            errors.append(f"{code}: 工作流必须以 qa_gate 质量门禁收尾")
        for node in role.workflow_nodes:
            if node in BANNED_WORKFLOW_NODES:
                errors.append(f"{code}: 禁止调用高危/终态节点 {node}")
            if node not in NODE_TO_AGENT:
                errors.append(f"{code}: 未知 Agent 节点 {node}")
        if not role.boundaries:
            errors.append(f"{code}: 未声明边界")
    return errors
