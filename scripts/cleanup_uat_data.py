# -*- coding: utf-8 -*-
"""一次性：清理集成测试数据（2026-12-23）。

- 删除 2 个测试案件及其 agent_runs / followups（成员/文档随 cases 级联）
- 停用 3 个测试账号（保留记录，不删行）
- 保留：审计日志（合规追加写）、支付订单（财务留痕）
"""
from sqlalchemy import select, delete

from backend.app.db.session import SessionLocal
from backend.app.models import AgentRun, Case, Followup, User

TEST_CASE_IDS = [
    "case_a3a82887012041c9b318880486509ae3",  # ZJL-WB-9ecad856
    "case_ba06a48084f84cbb98699dca028143bd",  # ZJL-WB-c91531ba
]
TEST_USERNAMES = ["uat.lawyer", "e2e.lawyer", "test.lawyer"]


def main():
    db = SessionLocal()
    try:
        fups = db.execute(
            delete(Followup).where(Followup.case_id.in_(TEST_CASE_IDS))
        ).rowcount
        runs = db.execute(
            delete(AgentRun).where(AgentRun.case_id.in_(TEST_CASE_IDS))
        ).rowcount
        cases = db.execute(
            delete(Case).where(Case.id.in_(TEST_CASE_IDS))
        ).rowcount
        print(f"deleted: followups={fups} agent_runs={runs} cases={cases}")

        for uname in TEST_USERNAMES:
            u = db.execute(select(User).where(User.username == uname)).scalar_one_or_none()
            if u:
                u.is_active = False
                print(f"deactivated: {uname}")
        db.commit()

        left = db.execute(select(Case.case_no)).scalars().all()
        print("remaining cases:", left)
    finally:
        db.close()


if __name__ == "__main__":
    main()
