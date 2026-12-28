"""法规时效库（SPEC 1.3.4 强制时效校验）

铁律②：永远禁止失效法条参与推理输出。
本模块是全系统法条引用的唯一权威校验入口：
- 检索默认只返回 effective 条款
- 任何 AI 输出中的法条引用必须经 verify_citation 核验
- 引用失效法条 → CitationError（QAGate/Governance 强制拦截）
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.core.utils import DomainError
from backend.app.models import LawArticle

# 法条引用正则：《法律名》第X条（支持中文数字条号与多款引用）
CITATION_PATTERN = re.compile(r"《(?P<law>[^》]{2,80}?)》第(?P<no>[零一二三四五六七八九十百千]+)条")

CHINESE_DIGITS = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

# 法域限制：专法只适用于特定案件类别（民法典等通用法不限）——防「张冠李戴」式误引
LAW_DOMAINS: dict[str, set[str]] = {
    "中华人民共和国劳动合同法": {"劳动"},
    "中华人民共和国公司法": {"商事"},
}


def domain_mismatch(law_name: str, case_category: str | None) -> str | None:
    """法域匹配检查：专法用错案件类别 → 返回不匹配原因（通用法/无类别返回 None）

    类别用前缀匹配：「劳动合同纠纷」命中域「劳动」；「合同纠纷」不命中。
    """
    domains = LAW_DOMAINS.get(law_name)
    if not domains or not case_category:
        return None
    if not any(case_category.startswith(d) for d in domains):
        return f"法域不匹配：{law_name} 仅适用于 {'/'.join(sorted(domains))} 类案件，本案为 {case_category}"
    return None


def cn_to_int(s: str) -> int:
    """中文数字条号转整数（支持 五百七十七 / 第一千二百六十 等写法）"""
    s = s.strip().lstrip("第").rstrip("条")
    if s.isdigit():
        return int(s)
    # 节解析：万/千/百/十
    total, section = 0, 0
    for ch in s:
        if ch in CHINESE_DIGITS:
            section = CHINESE_DIGITS[ch]
        elif ch == "十":
            section = (section or 1) * 10
            total += section
            section = 0
        elif ch == "百":
            section = (section or 1) * 100
            total += section
            section = 0
        elif ch == "千":
            section = (section or 1) * 1000
            total += section
            section = 0
        elif ch == "万":
            total = (total + section) * 10000
            section = 0
    return total + section


class CitationError(DomainError):
    """法条引用违规（失效法条/不存在的法条）——铁律②③强制拦截"""

    def __init__(self, message: str, code: str = "CITATION_VIOLATION", details: Any = None):
        super().__init__(message, code=code, details=details)


from typing import Any  # noqa: E402  （保持 dataclass 区干净）


@dataclass
class CitationCheck:
    law_name: str
    article_no: str
    found: bool
    validity: str | None
    content: str | None
    repealed_by: str | None
    ok: bool
    reason: str | None


class LawLibrary:
    """法规库访问层：检索、时效核验、引用校验"""

    def __init__(self, db: Session):
        self.db = db

    # ---------- 检索（默认硬过滤失效条款） ----------

    def search(self, keyword: str, *, include_repealed: bool = False, limit: int = 20) -> list[LawArticle]:
        """按法规名/条文内容检索。仅返回发布态条目，默认仅生效条款（铁律②）"""
        stmt = select(LawArticle).where(
            LawArticle.content.contains(keyword) | LawArticle.law_name.contains(keyword),
            or_(LawArticle.status.is_(None), LawArticle.status == "published"),
        )
        if not include_repealed:
            stmt = stmt.where(LawArticle.validity == "effective")
        stmt = stmt.limit(limit)
        return list(self.db.execute(stmt).scalars())

    def get(self, law_name: str, article_no: str) -> LawArticle | None:
        return self.db.execute(
            select(LawArticle).where(LawArticle.law_name == law_name, LawArticle.article_no == article_no)
        ).scalar_one_or_none()

    # ---------- 引用核验（铁律②③的唯一入口） ----------

    def verify_citation(self, law_name: str, article_no: str) -> CitationCheck:
        """核验单条法条引用：是否存在、是否生效"""
        art = self.get(law_name, article_no)
        if art is None:
            return CitationCheck(law_name, article_no, False, None, None, None, False, "法条不存在于法规库")
        if art.status not in (None, "published"):
            return CitationCheck(
                law_name,
                article_no,
                True,
                art.validity,
                art.content,
                art.repealed_by,
                False,
                f"法条未处于发布状态（当前 {art.status}），不得用于正式引用",
            )
        if art.validity != "effective":
            reason = f"法条已{art.validity}" + (f"（废止依据：{art.repealed_by}）" if art.repealed_by else "")
            return CitationCheck(law_name, article_no, True, art.validity, art.content, art.repealed_by, False, reason)
        return CitationCheck(law_name, article_no, True, art.validity, art.content, None, True, None)

    def verify_text_citations(self, text: str) -> tuple[list[CitationCheck], list[CitationCheck]]:
        """提取文本中全部《法》第X条引用并逐条核验。

        返回 (全部核验结果, 违规结果)。违规非空 → QAGate 必须拦截（铁律②）。
        """
        checks: list[CitationCheck] = []
        seen: set[tuple[str, str]] = set()
        for m in CITATION_PATTERN.finditer(text):
            law, no = m.group("law"), f"第{m.group('no')}条"
            if (law, no) in seen:
                continue
            seen.add((law, no))
            checks.append(self.verify_citation(law, no))
        violations = [c for c in checks if not c.ok]
        return checks, violations


def verify_citation(db: Session, law_name: str, article_no: str) -> CitationCheck:
    """模块级便捷入口"""
    return LawLibrary(db).verify_citation(law_name, article_no)
