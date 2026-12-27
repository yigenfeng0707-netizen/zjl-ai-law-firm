"""阶段二：法律本体 & 知识库 + Agent 运行记录

- 法律本体：本体实体、本体关系（SPEC 1.3.3 标准化本体，禁止 AI 自定义术语）
- 法规库：生效/失效法规条款 + 时效标记（铁律②：失效法条禁参与推理）
- 判例库、文书模板库、风险规则库（SPEC 1.3.4 知识库分层）
- 知识向量块：pgvector 检索 + 强制溯源 ID
- Agent 运行记录：幂等键 + 状态 + 审计（SPEC 1.4.2 全流程幂等/审计）

Revision ID: 0002_knowledge
Revises: 0001_initial
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_knowledge"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

def _dialect() -> str:
    return op.get_bind().dialect.name


def upgrade() -> None:
    # ================= 法律本体（SPEC 1.3.3） =================
    op.create_table(
        "ontology_entities",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),     # 标准化编码（如 ONT_PARTY）
        sa.Column("name", sa.String(128), nullable=False),                 # 标准名称（当事人/法律关系/…）
        sa.Column("category", sa.String(32), nullable=False),              # party/relation/right_duty/term/evidence/risk/article/precedent/procedure
        sa.Column("definition", sa.Text, nullable=False),                  # 标准定义（唯一权威解释，AI 不得自定义）
        sa.Column("aliases", sa.Text, nullable=True),                      # 同义词（JSON 数组）
        sa.Column("version", sa.String(16), nullable=False, default="1.0"),
        sa.Column("enabled", sa.Boolean, nullable=False, default=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_ontology_category", "ontology_entities", ["category"])

    op.create_table(
        "ontology_relations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("subject_code", sa.String(64), nullable=False),          # 主实体编码
        sa.Column("predicate", sa.String(64), nullable=False),             # 关系谓词（如 has_obligation/evidenced_by）
        sa.Column("object_code", sa.String(64), nullable=False),           # 客实体编码
        sa.Column("constraint_json", sa.Text, nullable=True),              # 关系约束（JSON）
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_ontology_rel_subject", "ontology_relations", ["subject_code", "predicate"])

    # ================= 法规库（SPEC 1.3.4：生效/失效分层 + 时效校验） =================
    op.create_table(
        "law_articles",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("law_name", sa.String(255), nullable=False),             # 法律名称（如 中华人民共和国民法典）
        sa.Column("article_no", sa.String(32), nullable=False),            # 条号（如 第五百七十七条）
        sa.Column("content", sa.Text, nullable=False),                     # 条文原文
        sa.Column("validity", sa.String(16), nullable=False),              # effective生效 / repealed已废止 / amended已修订
        sa.Column("effective_date", sa.Date, nullable=True),
        sa.Column("repeal_date", sa.Date, nullable=True),                  # 废止/失效日期
        sa.Column("repealed_by", sa.String(255), nullable=True),           # 废止依据（如 民法典第1260条）
        sa.Column("source", sa.String(255), nullable=True),                # 来源（官方公报等）
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("law_name", "article_no", name="uq_law_article"),
    )
    op.create_index("ix_law_validity", "law_articles", ["validity"])
    op.create_index("ix_law_name", "law_articles", ["law_name"])

    # ================= 判例库 =================
    op.create_table(
        "precedents",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("case_no", sa.String(128), nullable=False, unique=True), # 案号
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("court", sa.String(128), nullable=False),
        sa.Column("judgment_date", sa.Date, nullable=True),
        sa.Column("summary", sa.Text, nullable=False),                     # 裁判要旨
        sa.Column("holding", sa.Text, nullable=True),                      # 裁判结果
        sa.Column("validity", sa.String(16), nullable=False, default="effective"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    # ================= 文书模板库 =================
    op.create_table(
        "doc_templates",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),     # 模板编码（如 TPL_INDICTMENT 起诉状）
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("doc_type", sa.String(32), nullable=False),              # indictment/defense/lawyer_letter/urging_letter/evidence_list/opinion
        sa.Column("body", sa.Text, nullable=False),                        # 模板正文（{{占位符}}）
        sa.Column("required_fields", sa.Text, nullable=True),              # 必填字段（JSON 数组）
        sa.Column("version", sa.String(16), nullable=False, default="1.0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    # ================= 风险规则库 =================
    op.create_table(
        "risk_rules",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("rule_type", sa.String(32), nullable=False),             # contract/litigation/compliance
        sa.Column("pattern", sa.Text, nullable=False),                     # 触发模式（关键词/正则/语义描述）
        sa.Column("severity", sa.String(16), nullable=False),              # low/medium/high/critical
        sa.Column("suggestion", sa.Text, nullable=False),                  # 整改建议
        sa.Column("law_ref", sa.String(255), nullable=True),               # 关联法条溯源
        sa.Column("enabled", sa.Boolean, nullable=False, default=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_risk_rules_type", "risk_rules", ["rule_type", "severity"])

    # ================= 知识向量块（pgvector 检索 + 溯源） =================
    op.create_table(
        "kb_chunks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("source_type", sa.String(32), nullable=False),           # law/precedent/template/risk_rule/ontology
        sa.Column("source_id", sa.String(64), nullable=False),             # 溯源 ID（铁律③：每结论必绑溯源）
        sa.Column("chunk_text", sa.Text, nullable=False),
        sa.Column("embedding", sa.Text, nullable=False),  # PG 下 ALTER 为 vector(1024)
        sa.Column("validity", sa.String(16), nullable=False, default="effective"),  # 失效内容检索层拦截
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_kb_source", "kb_chunks", ["source_type", "source_id"])
    if _dialect() == "postgresql":
        op.execute("ALTER TABLE kb_chunks ALTER COLUMN embedding TYPE vector(1024) USING NULL")
        op.execute(
            "CREATE INDEX ix_kb_embedding_hnsw ON kb_chunks "
            "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
        )

    # ================= Agent 运行记录（幂等 + 审计 + 断点续跑依据） =================
    op.create_table(
        "agent_runs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("case_id", sa.String(64), nullable=False, index=True),
        sa.Column("agent_name", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False, unique=True),  # case+agent+输入哈希
        sa.Column("status", sa.String(16), nullable=False),                # running/success/failed/degraded
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("result_json", sa.Text, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("model_meta", sa.Text, nullable=True),                   # 模型调用元数据（成本/延迟/档位）
        sa.Column("duration_ms", sa.Integer, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_agent_runs_case", "agent_runs", ["case_id", "agent_name"])


def downgrade() -> None:
    if _dialect() == "postgresql":
        op.execute("DROP INDEX IF EXISTS ix_kb_embedding_hnsw")
    op.drop_table("agent_runs")
    op.drop_table("kb_chunks")
    op.drop_table("risk_rules")
    op.drop_table("doc_templates")
    op.drop_table("precedents")
    op.drop_table("law_articles")
    op.drop_table("ontology_relations")
    op.drop_table("ontology_entities")
