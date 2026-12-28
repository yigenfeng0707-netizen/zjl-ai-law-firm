"""测试公共夹具：SQLite + fakeredis，无需 docker"""

from __future__ import annotations

import os

# 必须在导入 app 模块前设置（session 级）
os.environ.setdefault("TEST_DATABASE_URL", "sqlite:///./test.db")
os.environ.setdefault("TEST_USE_FAKE_REDIS", "1")
os.environ.setdefault("SECRET_KEY", "unit-test-secret-key-32-chars-minimum!!")
os.environ.setdefault("FIELD_ENC_KEY", "")
os.environ.setdefault("LOG_FILE_ENABLED", "0")

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import backend.app.models  # noqa: F401,E402 确保模型注册到 Base.metadata
from backend.app.db.session import Base  # noqa: E402


@pytest.fixture(scope="session")
def engine():
    url = os.environ["TEST_DATABASE_URL"]
    eng = create_engine(
        url,
        connect_args={"check_same_thread": False} if url.startswith("sqlite") else {},
    )
    Base.metadata.create_all(eng)
    yield eng
    # PG（alembic 管理的集成库）不做 drop_all，保留触发器/索引等迁移产物
    if not url.startswith("postgresql"):
        Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture()
def db(engine):
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = Session()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture(autouse=True)
def _offline_embed(monkeypatch):
    """单测离线确定性向量化，避免本地 .env 外部 embedding 端点拖慢/阻塞测试"""
    from backend.app.knowledge import rag

    monkeypatch.setattr(rag, "embed", rag.mock_embed)


@pytest.fixture(autouse=True)
def _clean_users(db):
    """每测清业务数据；保留内置角色/权限表（幂等种子，模块级 fixture 依赖）"""
    from backend.app.models import (
        AgentRun,
        AuditLog,
        Case,
        CaseDocument,
        CaseMember,
        Client,
        ClientPortalAccount,
        DocumentAnnotation,
        DocumentSuggestion,
        DocumentVersion,
        DocumentWorkspace,
        EvidenceItem,
        KbChunk,
        LlmUsageRecord,
        Notification,
        NotificationEmailDelivery,
        OpsAlertEvent,
        Tenant,
        User,
        UserRole,
    )
    from backend.app.tenant.context import cross_tenant_scope

    with cross_tenant_scope():
        for model in (
            DocumentAnnotation,
            DocumentSuggestion,
            DocumentVersion,
            DocumentWorkspace,
            NotificationEmailDelivery,
            Notification,
            LlmUsageRecord,
            OpsAlertEvent,
            AgentRun,
            EvidenceItem,
            ClientPortalAccount,
            CaseDocument,
            CaseMember,
            Case,
            Client,
            UserRole,
            User,
        ):
            db.query(model).delete()
        db.query(Tenant).filter(Tenant.id != "default").delete()
        db.query(Tenant).filter(Tenant.id == "default").delete()
        db.add(Tenant(id="default", name="默认律所", status="active", max_cases=0, max_users=0))
        # PG 审计表为只追加（数据库触发器禁删）、知识库为持久种子数据，均跳过清理；仅 SQLite 测试库可清
        if db.get_bind().dialect.name != "postgresql":
            db.query(AuditLog).delete()
            db.query(KbChunk).delete()
    db.commit()
