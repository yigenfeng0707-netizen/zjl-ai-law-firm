"""魔搭创空间初始账号引导（幂等）：默认租户 + RBAC + 超管/律师演示账号。"""

import os

from sqlalchemy import select

from backend.app.crypto.service import encrypt_field
from backend.app.db.session import get_session_sync
from backend.app.models import Role, User, UserRole
from backend.app.rbac.service import seed_rbac
from backend.app.security.login_service import hash_password
from backend.app.tenant.context import tenant_context
from backend.app.tenant.service import ensure_default_tenant


def _ensure_user(db, username: str, password: str, email: str, role_code: str) -> None:
    u = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if u is None:
        u = User(
            username=username,
            email=email,
            password_hash=hash_password(password),
            real_name_encrypted=encrypt_field(username),
            is_active=True,
            tenant_id="default",
        )
        db.add(u)
        db.flush()
        role = db.execute(select(Role).where(Role.code == role_code)).scalar_one()
        db.add(UserRole(user_id=u.id, role_id=role.id))
        print(f"[space] created user {username} role={role_code}", flush=True)
    else:
        print(f"[space] user {username} already exists", flush=True)


def main() -> None:
    db = get_session_sync()
    try:
        with tenant_context("default"):
            seed_rbac(db)
            ensure_default_tenant(db)
            db.commit()
            admin_pwd = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "")
            if admin_pwd:
                _ensure_user(
                    db,
                    os.environ.get("BOOTSTRAP_ADMIN_USERNAME", "admin_zjl"),
                    admin_pwd,
                    "admin@zjl.law",
                    "super_admin",
                )
            lawyer_pwd = os.environ.get("BOOTSTRAP_LAWYER_PASSWORD", "")
            if lawyer_pwd:
                _ensure_user(db, "lawyer_zjl", lawyer_pwd, "lawyer@zjl.law", "lawyer")
            db.commit()
    finally:
        db.close()


if __name__ == "__main__":
    main()
