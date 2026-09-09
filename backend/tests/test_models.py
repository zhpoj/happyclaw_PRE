"""步骤 5 业务模型测试。

验证四张表（users / user_sessions / invite_codes / auth_audit_log）按设计建出，
以及几个"配错不报错但会静默出问题"的约束：
- 唯一约束（email / username / token_hash / code）
- 外键级联：会话随用户删除（CASCADE），审计/邀请随用户删除置空（SET NULL）
- 枚举退化成的 CHECK 约束：非法值写入即被拒
- 列级兜底属性（is_admin / is_revoked / is_exhausted）
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from backend.db import (
    AuthAuditLog,
    AuthEvent,
    InviteCode,
    User,
    UserRole,
    UserSession,
    UserStatus,
    get_session_factory,
    init_db,
)
from backend.db import session as session_module

MEMORY_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture
async def engine():
    eng = session_module.create_engine(MEMORY_URL, in_memory=True)
    await init_db(eng)
    yield eng
    await eng.dispose()


# ---------------------------------------------------------------- 建表
async def test_four_tables_exist(engine):
    """用子集判断而非相等：后续步骤会继续加表，那时不该误报这里失败。"""
    async with engine.connect() as conn:
        tables = await conn.run_sync(
            lambda sync_conn: inspect(sync_conn).get_table_names()
        )
    assert {
        "users",
        "user_sessions",
        "invite_codes",
        "auth_audit_log",
    } <= set(tables)


# ---------------------------------------------------------------- 唯一约束
async def test_users_email_unique(engine):
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(User(email="a@x.com", hashed_password="h"))
        s.add(User(email="a@x.com", hashed_password="h2"))
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


async def test_users_username_unique(engine):
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(User(username="bob", hashed_password="h"))
        s.add(User(username="bob", hashed_password="h2"))
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


async def test_session_token_hash_unique(engine):
    factory = get_session_factory(engine)
    async with factory() as s:
        user = User(email="u@x.com", hashed_password="h")
        s.add(user)
        await s.flush()
        s.add(UserSession(user_id=user.id, token_hash="same", expires_at=datetime.now(timezone.utc)))
        s.add(UserSession(user_id=user.id, token_hash="same", expires_at=datetime.now(timezone.utc)))
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


async def test_invite_code_unique(engine):
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(InviteCode(code="ABC", created_by=None))
        s.add(InviteCode(code="ABC", created_by=None))
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


# ---------------------------------------------------------------- 外键级联/置空
async def test_user_delete_cascades_sessions(engine):
    """用户删除 -> 会话必须立刻失效（CASCADE）。"""
    factory = get_session_factory(engine)
    async with factory() as s:
        user = User(email="c@x.com", hashed_password="h")
        s.add(user)
        await s.flush()
        s.add(UserSession(user_id=user.id, token_hash="abc", expires_at=datetime.now(timezone.utc)))
        await s.commit()

    async with factory() as s:
        user = await s.get(User, 1)
        await s.delete(user)
        await s.commit()

    async with factory() as s:
        n = (await s.execute(text("SELECT count(*) FROM user_sessions"))).scalar()
        assert n == 0


async def test_user_delete_sets_audit_log_null(engine):
    """用户删除 -> 审计日志保留，user_id 置空（SET NULL）。"""
    factory = get_session_factory(engine)
    async with factory() as s:
        user = User(email="d@x.com", hashed_password="h")
        s.add(user)
        await s.flush()
        s.add(AuthAuditLog(user_id=user.id, event=AuthEvent.LOGIN_SUCCESS))
        await s.commit()
        user_id = user.id

    async with factory() as s:
        user = await s.get(User, user_id)
        await s.delete(user)
        await s.commit()

    async with factory() as s:
        row = (await s.execute(text("SELECT user_id FROM auth_audit_log"))).scalar()
        assert row is None


async def test_user_delete_sets_invite_creator_null(engine):
    factory = get_session_factory(engine)
    async with factory() as s:
        user = User(email="e@x.com", hashed_password="h")
        s.add(user)
        await s.flush()
        s.add(InviteCode(code="XYZ", created_by=user.id))
        await s.commit()
        user_id = user.id

    async with factory() as s:
        user = await s.get(User, user_id)
        await s.delete(user)
        await s.commit()

    async with factory() as s:
        row = (await s.execute(text("SELECT created_by FROM invite_codes"))).scalar()
        assert row is None


# ---------------------------------------------------------------- 枚举 CHECK
async def test_invalid_user_role_rejected(engine):
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(User(email="f@x.com", hashed_password="h", role="superuser"))  # type: ignore[arg-type]
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


async def test_invalid_auth_event_rejected(engine):
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(AuthAuditLog(event="teleport"))  # type: ignore[arg-type]
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


# ---------------------------------------------------------------- 模型属性
def test_user_is_admin():
    assert User(role=UserRole.OWNER, hashed_password="x").is_admin
    assert User(role=UserRole.ADMIN, hashed_password="x").is_admin
    assert not User(role=UserRole.MEMBER, hashed_password="x").is_admin


def test_session_is_revoked():
    assert not UserSession(token_hash="t", expires_at=datetime.now(timezone.utc)).is_revoked
    assert UserSession(
        token_hash="t", expires_at=datetime.now(timezone.utc), revoked_at=datetime.now(timezone.utc)
    ).is_revoked


def test_invite_is_exhausted():
    code = InviteCode(code="C", max_uses=2, used_count=1)
    assert not code.is_exhausted
    code.used_count = 2
    assert code.is_exhausted
