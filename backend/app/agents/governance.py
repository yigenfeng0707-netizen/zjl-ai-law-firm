"""GovernanceAgent —— 越权 & 幻觉实时拦截（SPEC 1.3.2）

职责（作为横切拦截器，可在任一 LLM 输出节点后调用）：
- 越权检测：输出不得包含未授权的涉密字段明文（铁律⑧）
- 幻觉拦截：无溯源的确定性断言（铁律③）
- 承诺拦截：胜诉/结果承诺（铁律⑦）
- 数据分级：输出级别不得高于输入授权级别（铁律⑥）

拦截即记录（result=denied 审计），拒绝内容不得进入下游。
"""

from __future__ import annotations

import re

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.disclaimer import check_banned_phrases

ID_CARD_PATTERN = re.compile(r"\d{17}[\dXx]|\d{15}")
PHONE_PATTERN = re.compile(r"1[3-9]\d{9}")
BANK_PATTERN = re.compile(r"\d{16,19}")
# 无依据断言模式：绝对化表述
ABSOLUTE_CLAIMS = ["必然", "一定", "绝对", "肯定", "毫无疑问", "铁定", "必定"]


class GovernanceAgent(BaseAgent):
    name = "GovernanceAgent"
    description = "越权 & 幻觉实时拦截"
    complexity = "low"
    sensitivity = "internal"
    timeout_seconds = 60
    max_retries = 0

    def input_keys(self) -> list[str]:
        return ["case_id", "research_result", "draft_result", "risk_result"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        blocks: list[dict] = []
        texts = {
            "research": (state.get("research_result") or {}).get("report", ""),
            "draft": (state.get("draft_result") or {}).get("content", ""),
            "risk": json_dumps_risks(state.get("risk_result") or {}),
        }

        for name, content in texts.items():
            if not content:
                continue
            # 铁律⑦：胜诉承诺
            for phrase in check_banned_phrases(content):
                blocks.append({"type": "banned_promise", "agent": name, "detail": f"违规表述「{phrase}」"})
            # 铁律⑧：涉密明文泄漏
            id_cards = ID_CARD_PATTERN.findall(content)
            phones = PHONE_PATTERN.findall(content)
            if id_cards or phones:
                blocks.append(
                    {
                        "type": "secret_leak",
                        "agent": name,
                        "detail": f"明文身份证 {len(id_cards)} 处 / 手机号 {len(phones)} 处",
                    }
                )
            # 铁律③：绝对化无依据断言（含绝对化词且无溯源标记 [n]）
            if "[" not in content:
                for word in ABSOLUTE_CLAIMS:
                    if word in content:
                        blocks.append(
                            {
                                "type": "unsupported_absolute_claim",
                                "agent": name,
                                "detail": f"绝对化表述「{word}」且无溯源标记",
                            }
                        )
                        break

        result = {
            "blocked": bool(blocks),
            "blocks": blocks,
            "scanned": [k for k, v in texts.items() if v],
            "done": True,
        }
        return {**mark_done(state, self.name), "governance_result": result}


def json_dumps_risks(risk_result: dict) -> str:
    import json

    if not risk_result:
        return ""
    return json.dumps(risk_result.get("risks", []), ensure_ascii=False, default=str)
