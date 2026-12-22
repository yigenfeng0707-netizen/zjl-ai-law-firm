"""RBAC 与行级数据权限单元测试（SPEC 1.4.1 + 1.5 防越权）"""

import pytest

pytestmark = pytest.mark.unit

from backend.app.core.utils import PermissionDeniedError  # noqa: E402
from backend.app.models import Case, CaseMember, CaseRiskLevel, CaseStatus, Client, Role, User, UserRole  # noqa: E402
from backend.app.rbac.permissions import LAWYER_ROLES, ROLE_PERMISSIONS, RoleEnum  # noqa: E402
from backend.app.rbac.service import (  # noqa: E402
    can_access_case,
    can_approve_case,
    has_permission,
    is_lawyer,
    seed_rbac,
    visible_case_ids,
)


def _seed(db):
    seed_rbac(db)


def _user_with_roles(db, *role_enums: RoleEnum, username="u"):
    user = User(username=username, email=f"{username}@x.cn", password_hash="x")
    db.add(user)
    db.flush()
    for re_enum in role_enums:
        role = db.query(Role).filter(Role.code == re_enum.value).one()
        db.add(UserRole(user_id=user.id, role_id=role.id))
    db.flush()
    return user


def _make_case(db, client=None):
    import uuid

    client = client or Client(name_encrypted="enc", is_enterprise=False, level="secret")
    db.add(client)
    db.flush()
    case = Case(
        case_no=f"ZJL-2026-{uuid.uuid4().hex[:8].upper()}", title="合同纠纷", client_id=client.id,
        status=CaseStatus.INTAKE, risk_level=CaseRiskLevel.LOW, level="secret",
    )
    db.add(case)
    db.flush()
    return case


class TestSeed:
    def test_builtin_roles_and_permissions(self, db):
        _seed(db)
        codes = {r.code for r in db.query(Role).all()}
        assert codes == {r.value for r in RoleEnum}
        # 律师必须拥有案件终审权
        lawyer_perms = ROLE_PERMISSIONS[RoleEnum.LAWYER]
        assert "case:approve" in lawyer_perms


class TestPermissionMatrix:
    @pytest.mark.parametrize(
        "role,permission,expected",
        [
            (RoleEnum.LAWYER, "case:approve", True),
            (RoleEnum.PARALEGAL, "case:approve", False),   # 助理无终审权
            (RoleEnum.FINANCE, "finance:write", True),
            (RoleEnum.FINANCE, "case:approve", False),
            (RoleEnum.QA, "qa:gate", True),
            (RoleEnum.COMPLIANCE, "audit:export", True),
            (RoleEnum.CLIENT, "case:write", False),
            (RoleEnum.CLIENT, "case:read", True),
        ],
    )
    def test_matrix(self, db, role, permission, expected):
        _seed(db)
        user = _user_with_roles(db, role, username=f"t_{role.value}")
        assert has_permission(db, user, permission) is expected

    def test_require_raises(self, db):
        _seed(db)
        user = _user_with_roles(db, RoleEnum.PARALEGAL, username="t_para2")
        with pytest.raises(PermissionDeniedError):
            from backend.app.rbac.service import require_permission

            require_permission(db, user, "case:approve")


class TestRowLevelAccess:
    def test_member_can_read(self, db):
        _seed(db)
        user = _user_with_roles(db, RoleEnum.LAWYER, username="t_lawyer")
        case = _make_case(db)
        db.add(CaseMember(case_id=case.id, user_id=user.id, role_in_case="承办律师", can_read=True, can_write=True))
        db.flush()
        assert can_access_case(db, user, case.id)
        assert can_access_case(db, user, case.id, write=True)

    def test_non_member_blocked(self, db):
        """SPEC 1.5：员工无法查看非授权客户涉密数据"""
        _seed(db)
        user = _user_with_roles(db, RoleEnum.LAWYER, username="t_lawyer2")
        other = _user_with_roles(db, RoleEnum.LAWYER, username="t_lawyer3")
        case = _make_case(db)
        db.add(CaseMember(case_id=case.id, user_id=other.id, role_in_case="承办律师"))
        db.flush()
        assert not can_access_case(db, user, case.id)

    def test_write_requires_can_write(self, db):
        _seed(db)
        user = _user_with_roles(db, RoleEnum.PARALEGAL, username="t_para3")
        case = _make_case(db)
        db.add(CaseMember(case_id=case.id, user_id=user.id, role_in_case="助理", can_read=True, can_write=False))
        db.flush()
        assert can_access_case(db, user, case.id)
        assert not can_access_case(db, user, case.id, write=True)

    def test_client_sees_only_own_cases(self, db):
        _seed(db)
        client_user = _user_with_roles(db, RoleEnum.CLIENT, username="t_client")
        case = _make_case(db)
        db.add(CaseMember(case_id=case.id, user_id=client_user.id, role_in_case="客户"))
        db.flush()
        other_case = _make_case(db)
        db.flush()
        visible = visible_case_ids(db, client_user)
        assert case.id in visible
        assert other_case.id not in visible

    def test_approve_requires_lawyer_and_flag(self, db):
        _seed(db)
        para = _user_with_roles(db, RoleEnum.PARALEGAL, username="t_para4")
        lawyer = _user_with_roles(db, RoleEnum.LAWYER, username="t_lawyer4")
        case = _make_case(db)
        db.add(CaseMember(case_id=case.id, user_id=para.id, role_in_case="助理", can_approve=True))
        db.add(CaseMember(case_id=case.id, user_id=lawyer.id, role_in_case="承办律师", can_approve=True))
        db.flush()
        assert can_approve_case(db, lawyer, case.id)
        assert not can_approve_case(db, para, case.id)  # 铁律⑤：仅持证律师可终审

    def test_is_lawyer(self, db):
        _seed(db)
        assert is_lawyer(db, _user_with_roles(db, RoleEnum.LAWYER, username="t_lawyer5"))
        assert is_lawyer(db, _user_with_roles(db, RoleEnum.MANAGING_PARTNER, username="t_partner"))
        assert not is_lawyer(db, _user_with_roles(db, RoleEnum.FINANCE, username="t_fin"))
        assert LAWYER_ROLES == {RoleEnum.LAWYER, RoleEnum.MANAGING_PARTNER}
