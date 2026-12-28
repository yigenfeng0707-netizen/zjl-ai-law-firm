"""RAG 检索层（SPEC 1.3.4 RAG 生产级硬SPEC）

- 知识库分层：法规库 / 判例库 / 文书模板库 / 风险规则库（source_type 区分）
- 强制溯源：每个 chunk 绑定唯一 source_id，检索结果必须携带溯源
- 失效拦截：检索层硬过滤 validity != effective（铁律②）
- 脱敏检索：涉密材料检索走私有化路径，禁止公域模型处理敏感数据（铁律⑥）
"""

from __future__ import annotations

import hashlib
import json
import math
import re

import httpx
import structlog
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.models import KbChunk

logger = structlog.get_logger(__name__)

EMBED_DIM = 1024


# ================= 向量化 =================


def mock_embed(text: str) -> list[float]:
    """确定性 Mock 向量：字符 bigram 哈希词袋（单测/无密钥环境用）

    语义近似能力有限，但同文确定性、关键词重叠产生可用余弦相似度，
    保证编排与检索链路可验证。生产必须配置真实 embedding 端点。
    """
    vec = [0.0] * EMBED_DIM
    grams = re.findall(r"[\u4e00-\u9fa5a-zA-Z0-9]+", text.lower())
    for g in grams:
        padded = f"#{g}#"
        for i in range(len(padded) - 1):
            bg = padded[i : i + 2]
            h = int(hashlib.md5(bg.encode(), usedforsecurity=False).hexdigest(), 16)
            vec[h % EMBED_DIM] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def embed(text: str) -> list[float]:
    """生产向量化：OpenAI 兼容 /embeddings（独立端点，本地 Ollama 优先）；不可用时回退 Mock 向量

    注意：切换 embedding 端点/模型后必须重跑种子（python -m backend.app.knowledge.seed）
    重建全部向量块，保证向量空间一致。
    """
    s = get_settings()
    base = s.llm_embed_base or s.llm_api_base
    key = s.llm_embed_key or s.llm_api_key
    if base and key:
        try:
            resp = httpx.post(
                f"{base.rstrip('/')}/embeddings",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": s.llm_embed_model, "input": text},
                timeout=120,
            )
            resp.raise_for_status()
            return resp.json()["data"][0]["embedding"]
        except Exception as e:  # noqa: BLE001
            if s.is_production:
                # SPEC KB-03：生产禁止静默回退 Mock 向量（向量空间不一致会污染检索）
                logger.error("embed_api_failed_production", error=str(e)[:150])
                from backend.app.core.utils import DomainError

                raise DomainError("向量化服务不可用，生产环境禁止回退 Mock 向量", code="EMBED_UNAVAILABLE") from e
            logger.warning("embed_api_failed_fallback_mock", error=str(e)[:150])
    return mock_embed(text)


# ================= 检索结果 =================


class KBHit:
    """检索命中（强制携带溯源）"""

    __slots__ = ("chunk_id", "source_type", "source_id", "chunk_text", "score", "validity")

    def __init__(self, chunk_id: str, source_type: str, source_id: str, chunk_text: str, score: float, validity: str):
        self.chunk_id = chunk_id
        self.source_type = source_type
        self.source_id = source_id
        self.chunk_text = chunk_text
        self.score = score
        self.validity = validity

    def provenance(self) -> dict:
        """溯源标识（铁律③：每句 AI 结论必须绑定唯一溯源 ID）"""
        return {"source_type": self.source_type, "source_id": self.source_id, "chunk_id": self.chunk_id}

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "chunk_text": self.chunk_text,
            "score": round(self.score, 4),
            "validity": self.validity,
            "provenance": self.provenance(),
        }


class KnowledgeRAG:
    """知识库检索（检索层硬过滤失效内容）"""

    def __init__(self, db: Session):
        self.db = db
        self.is_pg = db.get_bind().dialect.name == "postgresql"

    # ---------- 写入 ----------

    def upsert_chunk(
        self, *, source_type: str, source_id: str, chunk_text: str, validity: str = "effective"
    ) -> KbChunk:
        """写入/更新知识块（内容变更时向量同步重建）"""
        vec = embed(chunk_text)
        existing_id = self.db.execute(
            text("SELECT id FROM kb_chunks WHERE source_type=:st AND source_id=:sid"),
            {"st": source_type, "sid": source_id},
        ).scalar_one_or_none()
        if existing_id:
            if self.is_pg:
                self.db.execute(
                    text(
                        "UPDATE kb_chunks SET chunk_text=:ct, embedding=CAST(:em AS vector), validity=:v WHERE id=:id"
                    ),
                    {"ct": chunk_text, "em": json.dumps(vec), "v": validity, "id": existing_id},
                )
            else:
                self.db.execute(
                    text("UPDATE kb_chunks SET chunk_text=:ct, embedding=:em, validity=:v WHERE id=:id"),
                    {"ct": chunk_text, "em": json.dumps(vec), "v": validity, "id": existing_id},
                )
            return self.db.get(KbChunk, existing_id)
        kb = KbChunk(
            source_type=source_type,
            source_id=source_id,
            chunk_text=chunk_text,
            embedding=vec,
            validity=validity,
        )
        self.db.add(kb)
        self.db.flush()
        return kb

    # ---------- 检索 ----------

    def search(
        self,
        query: str,
        *,
        source_types: list[str] | None = None,
        top_k: int = 5,
        min_score: float = 0.0,
        include_repealed: bool = False,
    ) -> list[KBHit]:
        """向量检索。默认硬过滤失效内容（铁律②）。

        PG 走 pgvector 余弦距离；SQLite（单测）降级为内存余弦。
        """
        qvec = embed(query)
        if self.is_pg:
            return self._search_pg(qvec, source_types, top_k, min_score, include_repealed)
        return self._search_memory(qvec, source_types, top_k, min_score, include_repealed)

    # 草稿/待复核/已下线来源不得通过残留 kb_chunks 泄露进检索结果
    _PG_SEARCH_SQL = """
        SELECT id, source_type, source_id, chunk_text, validity,
               1 - (embedding <=> CAST(:qv AS vector)) AS score
        FROM kb_chunks
        WHERE (:inc_repealed OR validity = 'effective')
        AND (
            source_type NOT IN ('law', 'precedent', 'risk_rule')
            OR (source_type = 'law' AND EXISTS (
                SELECT 1 FROM law_articles t WHERE t.id = source_id
                AND COALESCE(t.status, 'published') = 'published'
                AND (:inc_repealed OR t.validity = 'effective')
            ))
            OR (source_type = 'precedent' AND EXISTS (
                SELECT 1 FROM precedents t WHERE t.id = source_id
                AND COALESCE(t.status, 'published') = 'published'
                AND (:inc_repealed OR t.validity = 'effective')
            ))
            OR (source_type = 'risk_rule' AND EXISTS (
                SELECT 1 FROM risk_rules t WHERE t.id = source_id
                AND COALESCE(t.status, 'published') = 'published' AND t.enabled = TRUE
            ))
        )
    """

    def _search_pg(self, qvec, source_types, top_k, min_score, include_repealed) -> list[KBHit]:
        sql = self._PG_SEARCH_SQL
        params: dict = {"qv": json.dumps(qvec), "inc_repealed": include_repealed}
        if source_types:
            sql += " AND source_type = ANY(:sts)"
            params["sts"] = source_types
        sql += " ORDER BY embedding <=> CAST(:qv AS vector) LIMIT :k"
        params["k"] = top_k
        rows = self.db.execute(text(sql), params).fetchall()
        return [KBHit(r[0], r[1], r[2], r[3], float(r[5]), r[4]) for r in rows if float(r[5]) >= min_score]

    def _source_states(self) -> dict[str, dict[str, tuple]]:
        return {
            "law": {
                r[0]: (r[1] or "published", r[2])
                for r in self.db.execute(text("SELECT id, status, validity FROM law_articles")).fetchall()
            },
            "precedent": {
                r[0]: (r[1] or "published", r[2])
                for r in self.db.execute(text("SELECT id, status, validity FROM precedents")).fetchall()
            },
            "risk_rule": {
                r[0]: (r[1] or "published", bool(r[2]))
                for r in self.db.execute(text("SELECT id, status, enabled FROM risk_rules")).fetchall()
            },
        }

    def _source_visible(
        self, source_type: str, source_id: str, states: dict[str, dict[str, tuple]], inc_rep: bool
    ) -> bool:
        if source_type not in states:
            return True
        state = states[source_type].get(source_id)
        if state is None or state[0] != "published":
            return False
        if source_type in ("law", "precedent"):
            return inc_rep or state[1] == "effective"
        return bool(state[1])  # risk_rule.enabled

    def _search_memory(self, qvec, source_types, top_k, min_score, include_repealed) -> list[KBHit]:
        stmt = text("SELECT id, source_type, source_id, chunk_text, embedding, validity FROM kb_chunks")
        rows = self.db.execute(stmt).fetchall()
        states = self._source_states()
        hits = []
        for r in rows:
            if source_types and r[1] not in source_types:
                continue
            if not include_repealed and r[5] != "effective":
                continue
            if not self._source_visible(r[1], r[2], states, include_repealed):
                continue
            try:
                vec = r[4] if isinstance(r[4], list) else json.loads(r[4])
            except (TypeError, json.JSONDecodeError):
                continue
            score = sum(a * b for a, b in zip(qvec, vec, strict=False))
            hits.append(KBHit(r[0], r[1], r[2], r[3], score, r[5]))
        hits.sort(key=lambda h: -h.score)
        return [h for h in hits[:top_k] if h.score >= min_score]
