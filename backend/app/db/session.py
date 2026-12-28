"""数据库会话与 Base（SPEC 1.4.1：PostgreSQL16 + pgvector；单测可切 SQLite）"""

from __future__ import annotations

import os
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.app.core.config import get_settings


class Base(DeclarativeBase):
    """所有 ORM 模型的基类"""


def _database_url() -> str:
    """允许测试通过环境变量切换到 SQLite（不污染生产配置）"""
    override = os.getenv("TEST_DATABASE_URL")
    if override:
        return override
    return get_settings().database_url


# 连接池预算须满足：API_WORKERS*(DB_POOL_SIZE+DB_MAX_OVERFLOW) + WORKER_DB_POOL < PG max_connections
engine = create_engine(
    _database_url(),
    pool_pre_ping=True,  # 连接断开自动重连
    pool_size=int(os.getenv("DB_POOL_SIZE", "12")),
    max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "8")),
    pool_timeout=int(os.getenv("DB_POOL_TIMEOUT", "15")),
    echo=False,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖：请求级会话，异常自动回滚"""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_session_sync() -> Session:
    """非请求上下文（Celery worker / 后台任务）使用的显式会话，调用方负责 close"""
    return SessionLocal()


# 挂载多租户 do_orm_execute / before_flush 强制过滤监听器（SEC-05）
from backend.app.tenant import orm as _tenant_orm  # noqa: E402,F401
