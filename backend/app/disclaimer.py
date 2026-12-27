"""
SPEC 铁律①：AI 输出统一免责声明

所有系统输出默认标注：【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】
（SPEC 1.1 执业红线强制）
"""

from __future__ import annotations

DISCLAIMER = "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】"

# 显式 AI 生成内容标识（《人工智能生成合成内容标识办法》要求；与免责声明配套展示）
AI_EXPLICIT_LABEL = "【AI生成】本内容由人工智能辅助生成，须经执业律师终审后对外生效。"
AI_IMPLICIT_METADATA = {
    "ai_generated": True,
    "ai_generated_by": "紫荆莲AI律所平台",
    "ai_label": AI_EXPLICIT_LABEL,
    "requires_lawyer_review": True,
}

# 禁止出现的承诺性表述（SPEC 1.1：禁止"无人律所/AI律师/自动办案/胜诉保障"）
BANNED_PHRASES = (
    "无人律所",
    "AI律师",
    "自动办案",
    "胜诉保障",
    "胜诉承诺",
    "保证胜诉",
    "包胜诉",
    "必胜",
    "稳赢",
    "100%胜诉",
)


def stamp_disclaimer(content: str, *, always: bool = False) -> str:
    """给 AI 输出文本追加免责声明（幂等：已包含不重复追加）"""
    if not content:
        return content
    if DISCLAIMER in content:
        return content
    if always or _looks_like_ai_output(content):
        return f"{content}\n\n{DISCLAIMER}"
    return content


def _looks_like_ai_output(content: str) -> bool:
    markers = ("AI辅助", "AI生成", "系统建议", "草稿", "分析结论", "风险提示")
    return any(m in content for m in markers)


def check_banned_phrases(content: str) -> list[str]:
    """违规承诺检测（RedTeam/Governance/QAGate 复用；返回命中词）

    否定语境豁免：AI 输出中的免责声明式表述（如「不作胜诉承诺」「不承诺胜诉」）
    属合规表述，不判违规——仅命中「肯定式承诺」才算违规。
    """
    hits: list[str] = []
    _NEGATIONS = ("不", "禁止", "不得", "无", "非", "拒绝", "放弃", "并非", "没有", "勿")
    for phrase in BANNED_PHRASES:
        start = 0
        flagged = False
        while True:
            idx = content.find(phrase, start)
            if idx == -1:
                break
            prefix = content[max(0, idx - 6) : idx]
            if not any(neg in prefix for neg in _NEGATIONS):
                flagged = True
                break
            start = idx + len(phrase)
        if flagged:
            hits.append(phrase)
    return hits
