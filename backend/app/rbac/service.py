"""
RBAC 运行时：权限校验 + 行级数据权限（SPEC 1.5 防越权）

核心原则：
- 功能权限（RBAC）：角色 → 权限点 → API 放行/拒绝
- 行级权限：用户 → case_members → 具体案件可见性（员工无法查看非授权客户涉密数据）
- 越权拦截同样写入审计日志（result=denied）
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from backend.app.core.utils import PermissionDeniedError
from backend.app.models import Case, CaseMember, Role, RolePermission, User, UserRole
from backend.app.rbac.permissions import LAWYER_ROLES, PERMISSION_CODES, ROLE_NAMES, ROLE_PERMISSIONS, RoleEnum

if TYPE_CHECKING:
    pass


def user_permission_codes(db: Session, user: User) -> set[str]:
    """用户全部权限点（跨角色并集，缓存在会话内）"""
    cached = getattr(user, "_perm_cache", None)
    if cached is not None:
        return cached
    rows = db.execute(
        select(RolePermission.permission_id)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == user.id)
    ).all()
    from backend.app.models import Permission

    perm_ids = {r[0] for r in rows}
    if perm_ids:
        codes = {
            code
            for code, pid in db.execute(select(Permission.code, Permission.id).where(Permission.id.in_(perm_ids))).all()
            for code in [code]
        }
    else:
        codes = set()
    user._perm_cache = codes  # type: ignore[attr-defined]
    return codes


def has_permission(db: Session, user: User, code: str) -> bool:
    return code in user_permission_codes(db, user)


def require_permission(db: Session, user: User, code: str) -> None:
    """功能权限断言；拒绝抛 PermissionDeniedError（由中间件统一审计）"""
    if not has_permission(db, user, code):
        raise PermissionDeniedError(f"缺少权限点 [{code}]")


# ================= 行级数据权限 =================


def can_access_case(db: Session, user: User, case_id: str, *, write: bool = False) -> bool:
    """案件级行级权限： SUPER_ADMIN/ADMIN 全量；其余走 case_members 表

    :param write: 需要 can_write 权限（编辑案件/文书）
    """
    if user.is_active is False or user.is_locked:
        return False
    # 租户级存在性校验（含 admin 快捷分支）：跨租户案件在本租户上下文查不到 → 拒绝
    if not db.execute(select(exists().where(Case.id == case_id))).scalar():
        return False
    role_codes = _user_role_codes(db, user)
    if RoleEnum.SUPER_ADMIN in role_codes or RoleEnum.ADMIN in role_codes:
        return True
    conds = [CaseMember.user_id == user.id, CaseMember.case_id == case_id, CaseMember.can_read.is_(True)]
    if write:
        conds.append(CaseMember.can_write.is_(True))
    return bool(db.execute(select(exists().where(*conds))).scalar())


def can_approve_case(db: Session, user: User, case_id: str) -> bool:
    """律师终审权：执业律师角色 + 案件 can_approve（SPEC 铁律⑤：禁止绕过律师终审交付）"""
    role_codes = _user_role_codes(db, user)
    if not (set(LAWYER_ROLES) & role_codes):
        return False
    if not db.execute(select(exists().where(Case.id == case_id))).scalar():
        return False
    return bool(
        db.execute(
            select(
                exists().where(
                    CaseMember.user_id == user.id,
                    CaseMember.case_id == case_id,
                    CaseMember.can_approve.is_(True),
                )
            )
        ).scalar()
    )


def visible_case_ids(db: Session, user: User) -> list[str] | None:
    """返回用户可见案件 ID 列表；None 表示全量（超管/管理员）"""
    role_codes = _user_role_codes(db, user)
    if RoleEnum.SUPER_ADMIN in role_codes or RoleEnum.ADMIN in role_codes:
        return None
    rows = db.execute(
        select(CaseMember.case_id).where(CaseMember.user_id == user.id, CaseMember.can_read.is_(True))
    ).all()
    return [r[0] for r in rows]


def _user_role_codes(db: Session, user: User) -> set[RoleEnum]:
    cached = getattr(user, "_role_cache", None)
    if cached is not None:
        return cached
    rows = db.execute(
        select(Role.code).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == user.id)
    ).all()
    codes = {RoleEnum(r[0]) for r in rows}
    user._role_cache = codes  # type: ignore[attr-defined]
    return codes


def is_lawyer(db: Session, user: User) -> bool:
    return bool(_user_role_codes(db, user) & LAWYER_ROLES)


def filter_cases_for_user(db: Session, user: User, query):
    """在查询上自动追加行级权限过滤（列表查询统一入口）"""
    ids = visible_case_ids(db, user)
    if ids is None:
        return query
    return query.where(Case.id.in_(ids))


# ================= 初始化内置角色 =================


def seed_rbac(db: Session) -> None:
    """写入内置 9 角色与权限矩阵（幂等，迁移后/首次启动调用）"""
    from backend.app.models import Permission

    # 权限点
    perm_map: dict[str, Permission] = {}
    for code, name in PERMISSION_CODES.items():
        obj = db.execute(select(Permission).where(Permission.code == code)).scalar_one_or_none()
        if obj is None:
            obj = Permission(code=code, name=name)
            db.add(obj)
        perm_map[code] = obj
    # 角色
    role_map: dict[str, Role] = {}
    for role_enum, _perms in ROLE_PERMISSIONS.items():
        obj = db.execute(select(Role).where(Role.code == role_enum.value)).scalar_one_or_none()
        if obj is None:
            obj = Role(
                code=role_enum.value,
                name=ROLE_NAMES[role_enum],
                description=f"内置角色 {ROLE_NAMES[role_enum]}（SPEC 固定，禁止删除）",
                is_builtin=True,
            )
            db.add(obj)
        role_map[role_enum.value] = obj
    db.flush()
    # 角色-权限
    for role_enum, perms in ROLE_PERMISSIONS.items():
        role = role_map[role_enum.value]
        existing = {
            rp.permission_id
            for rp in db.execute(select(RolePermission).where(RolePermission.role_id == role.id)).scalars().all()
        }
        for code in perms:
            pid = perm_map[code].id
            if pid not in existing:
                db.add(RolePermission(role_id=role.id, permission_id=pid))
    db.commit()
