# -*- coding: utf-8 -*-
"""生产环境账号引导（一次性）：创建管理员/律师/财务账号并绑定角色。

用法：docker cp 进 zjl-api 容器后执行 python /tmp/bootstrap_prod_users.py
幂等：用户名已存在则跳过。
"""
from sqlalchemy import select

from backend.app.crypto.service import encrypt_field
from backend.app.db.session import SessionLocal
from backend.app.models import Role, User, UserRole
from backend.app.security.login_service import hash_password

USERS = [
    ("admin_zjl", "admin@zjl.law", "Zjl#Admin2026", ["super_admin"]),
    ("lawyer_zjl", "lawyer@zjl.law", "Zjl#Lawyer2026", ["lawyer"]),
    ("finance_zjl", "finance@zjl.law", "Zjl#Finance2026", ["finance"]),
]


def main():
    db = SessionLocal()
    try:
        for username, email, password, roles in USERS:
            if db.execute(select(User).where(User.username == username)).first():
                print(f"skip {username} (exists)")
                continue
            user = User(
                username=username,
                email=email,
                password_hash=hash_password(password),
                real_name_encrypted=encrypt_field(username),
            )
            db.add(user)
            db.flush()
            for code in roles:
                role = db.execute(select(Role).where(Role.code == code)).scalar_one_or_none()
                if not role:
                    print(f"!! role {code} missing")
                    continue
                db.add(UserRole(user_id=user.id, role_id=role.id))
            print(f"created {username} roles={roles}")
        db.commit()
    finally:
        db.close()


if __name__ == "__main__":
    main()
