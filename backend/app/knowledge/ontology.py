"""法律本体库（SPEC 1.3.3）

本体约束：禁止 AI 自定义法律术语、法律关系、权利义务，所有推理必须映射标准化本体库。
本模块提供本体查询与"术语→本体编码"强制映射；映射失败即视为未 grounding，禁止输出。
"""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import OntologyEntity, OntologyRelation

# 本体类别（SPEC 1.3.3 核心本体实体）
CATEGORIES = {
    "party": "当事人",
    "relation": "法律关系",
    "right_duty": "权利义务",
    "term": "合同条款",
    "breach": "违约行为",
    "claim_basis": "请求权基础",
    "evidence": "证据",
    "risk": "法律风险",
    "article": "法条",
    "precedent": "判例",
    "procedure": "案件流程节点",
}


class OntologyLibrary:
    """本体库访问层"""

    def __init__(self, db: Session):
        self.db = db

    def get_by_code(self, code: str) -> OntologyEntity | None:
        return self.db.execute(
            select(OntologyEntity).where(OntologyEntity.code == code, OntologyEntity.enabled.is_(True))
        ).scalar_one_or_none()

    def list_by_category(self, category: str) -> list[OntologyEntity]:
        return list(
            self.db.execute(
                select(OntologyEntity).where(
                    OntologyEntity.category == category, OntologyEntity.enabled.is_(True)
                )
            ).scalars()
        )

    def relations_of(self, subject_code: str) -> list[OntologyRelation]:
        return list(
            self.db.execute(
                select(OntologyRelation).where(OntologyRelation.subject_code == subject_code)
            ).scalars()
        )

    def resolve_term(self, term: str) -> OntologyEntity | None:
        """术语 → 标准本体（按名称/别名精确匹配；未命中返回 None，调用方必须处理）"""
        stmt = select(OntologyEntity).where(
            OntologyEntity.enabled.is_(True),
            OntologyEntity.name == term,
        )
        hit = self.db.execute(stmt).scalar_one_or_none()
        if hit:
            return hit
        # 别名匹配（JSON 数组包含）
        for ent in self.db.execute(select(OntologyEntity).where(OntologyEntity.enabled.is_(True))).scalars():
            aliases = json.loads(ent.aliases) if ent.aliases else []
            if term in aliases:
                return ent
        return None

    def map_terms(self, terms: list[str]) -> tuple[dict[str, str], list[str]]:
        """批量映射术语到本体编码。

        返回 ({术语: 本体编码}, 未映射术语列表)。未映射术语必须进入人工澄清，
        严禁 AI 自行解释（SPEC 1.3.3 本体约束）。
        """
        mapped, unmapped = {}, []
        for t in terms:
            ent = self.resolve_term(t)
            if ent:
                mapped[t] = ent.code
            else:
                unmapped.append(t)
        return mapped, unmapped
