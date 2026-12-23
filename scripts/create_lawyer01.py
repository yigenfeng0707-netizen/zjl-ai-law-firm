# -*- coding: utf-8 -*-
"""一次性：创建 1号律师（lawyer01）账号。幂等。"""
from sqlalchemy import select

from backend.app.crypto.service import encrypt_field
from backend.app.db.session import SessionLocal
from backend.app.models import Role, User, UserRole
from backend.app.security.login_service import hash_password

USERNAME = "lawyer01"
EMAIL = "lawyer01@zjl.law"
PASSWORD = "Zjl#Lawyer01@2026"
REAL_NAME = "一号律师"


def main():
    db = SessionLocal()
    try:
        if db.execute(select(User).where(User.username == USERNAME)).first():
            print(f"skip {USERNAME} (exists)")
            return
        user = User(
            username=USERNAME,
            email=EMAIL,
            password_hash=hash_password(PASSWORD),
            real_name_encrypted=encrypt_field(REAL_NAME),
        )
        db.add(user)
        db.flush()
        role = db.execute(select(Role).where(Role.code == "lawyer")).scalar_one()
        db.add(UserRole(user_id=user.id, role_id=role.id))
        db.commit()
        print(f"created {USERNAME} role=lawyer real_name={REAL_NAME}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
