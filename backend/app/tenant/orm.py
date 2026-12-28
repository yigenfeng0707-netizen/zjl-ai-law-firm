"""多租户 ORM 基座：TenantScoped 混入 + Session 级强制过滤与写入归属钩子"""

from __future__ import annotations

from sqlalchemy import String, event
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.app.tenant.context import (
    DEFAULT_TENANT_ID,
    get_current_tenant_id,
    is_cross_tenant_scope,
)

# 中心平台共享表（不加 tenant_id）：RBAC 字典/关联表 + 公共法律知识底座 + 租户主表自身
SHARED_PLATFORM_TABLES = frozenset(
    {
        "tenants",
        "roles",
        "permissions",
        "role_permissions",
        "user_roles",
        "ontology_entities",
        "ontology_relations",
        "law_articles",
        "law_versions",
        "precedents",
        "doc_templates",
        "risk_rules",
        "kb_change_logs",
        "kb_chunks",
    }
)


class TenantScoped:
    """所有业务表继承此混入：自带非空 tenant_id（默认 default 兼容旧单租户数据）"""

    tenant_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        server_default=DEFAULT_TENANT_ID,
        index=True,
    )


@event.listens_for(Session, "do_orm_execute")
def _enforce_tenant_filter(execute_state) -> None:
    """对所有 ORM SELECT/UPDATE/DELETE 强制追加当前租户条件（含 db.get、聚合与批量更新删除）"""
    if execute_state.execution_options.get("skip_tenant_filter"):
        return
    if is_cross_tenant_scope() or execute_state.is_column_load:
        return
    if not (execute_state.is_select or execute_state.is_update or execute_state.is_delete):
        return
    mappers = execute_state.all_mappers or set()
    classes = {
        m.class_ for m in mappers if m is not None and isinstance(m.class_, type) and issubclass(m.class_, TenantScoped)
    }
    if not classes:
        return
    tid = get_current_tenant_id()
    stmt = execute_state.statement
    for cls in classes:
        stmt = stmt.where(cls.tenant_id == tid)
    execute_state.statement = stmt


@event.listens_for(Session, "before_flush")
def _enforce_tenant_on_flush(session: Session, flush_context, instances) -> None:
    """写入前强制归属当前租户，防止客户端伪造 tenant_id 跨租户写入"""
    cross = is_cross_tenant_scope()
    current_tid = get_current_tenant_id()
    for obj in session.new:
        if isinstance(obj, TenantScoped):
            if not cross or not getattr(obj, "tenant_id", None):
                obj.tenant_id = current_tid
