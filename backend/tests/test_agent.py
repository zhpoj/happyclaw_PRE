"""步骤 6 核心产品模型测试。

重点验证"删用户"这条完整的清理链（CASCADE 一路传下去），
以及几个配错不报错的约束：绑定去重、slug 唯一、枚举 CHECK、续约判定。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from backend.db import (
    AgentProfile,
    RunMode,
    RuntimeSessionStatus,
    User,
    UserRole,
    Workspace,
    WorkspaceAgentProfile,
    WorkspaceRuntimeSession,
    WorkspaceStatus,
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


@pytest.fixture
async def user_id(engine):
    """造一个用户，返回其 id，供后续用例挂 Agent / 工作区。"""
    factory = get_session_factory(engine)
    async with factory() as s:
        user = User(email="owner@x.com", hashed_password="h", role=UserRole.OWNER)
        s.add(user)
        await s.commit()
        return user.id


async def _make_agent(engine, owner_id: int, name: str = "助手") -> int:
    factory = get_session_factory(engine)
    async with factory() as s:
        agent = AgentProfile(owner_id=owner_id, name=name)
        s.add(agent)
        await s.commit()
        return agent.id


async def _make_workspace(engine, owner_id: int, slug: str = "ws-1") -> int:
    factory = get_session_factory(engine)
    async with factory() as s:
        ws = Workspace(owner_id=owner_id, name="工作区", slug=slug)
        s.add(ws)
        await s.commit()
        return ws.id


# ---------------------------------------------------------------- 建表
async def test_step6_tables_exist(engine):
    async with engine.connect() as conn:
        tables = await conn.run_sync(
            lambda sync_conn: inspect(sync_conn).get_table_names()
        )
    assert {
        "agent_profiles",
        "workspaces",
        "workspace_agent_profiles",
        "workspace_runtime_sessions",
    } <= set(tables)


# ---------------------------------------------------------------- 唯一约束
async def test_workspace_slug_unique(engine, user_id):
    """slug 决定工作区目录名，重复会导致两个工作区共用同一份文件。"""
    await _make_workspace(engine, user_id, "same-slug")
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(Workspace(owner_id=user_id, name="另一个", slug="same-slug"))
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


async def test_agent_name_unique_per_owner(engine, user_id):
    await _make_agent(engine, user_id, "重名")
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(AgentProfile(owner_id=user_id, name="重名"))
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


async def test_same_agent_name_allowed_across_owners(engine, user_id):
    """重名约束只在单用户内生效，不同用户间允许同名。"""
    await _make_agent(engine, user_id, "通用助手")
    factory = get_session_factory(engine)
    async with factory() as s:
        other = User(email="other@x.com", hashed_password="h")
        s.add(other)
        await s.flush()
        s.add(AgentProfile(owner_id=other.id, name="通用助手"))
        await s.commit()  # 不该抛错


async def test_binding_pair_unique(engine, user_id):
    """同一个 Agent 不能重复挂到同一个工作区，否则调用时有歧义。"""
    agent_id = await _make_agent(engine, user_id)
    ws_id = await _make_workspace(engine, user_id)
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(WorkspaceAgentProfile(workspace_id=ws_id, agent_profile_id=agent_id))
        await s.commit()

    async with factory() as s:
        s.add(WorkspaceAgentProfile(workspace_id=ws_id, agent_profile_id=agent_id))
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


async def test_external_session_id_unique(engine, user_id):
    ws_id = await _make_workspace(engine, user_id)
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(WorkspaceRuntimeSession(workspace_id=ws_id, external_session_id="ext-1"))
        await s.commit()

    async with factory() as s:
        s.add(WorkspaceRuntimeSession(workspace_id=ws_id, external_session_id="ext-1"))
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


# ---------------------------------------------------------------- 级联清理链
async def test_delete_user_cascades_agents_and_workspaces(engine, user_id):
    """删用户 -> 其 Agent 与工作区必须一并清除，不留孤儿资产。"""
    agent_id = await _make_agent(engine, user_id)
    ws_id = await _make_workspace(engine, user_id)

    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(WorkspaceAgentProfile(workspace_id=ws_id, agent_profile_id=agent_id))
        await s.commit()

    async with factory() as s:
        await s.delete(await s.get(User, user_id))
        await s.commit()

    async with factory() as s:
        assert (await s.execute(text("SELECT count(*) FROM agent_profiles"))).scalar() == 0
        assert (await s.execute(text("SELECT count(*) FROM workspaces"))).scalar() == 0


async def test_delete_workspace_cascades_bindings_and_sessions(engine, user_id):
    """删工作区 -> 绑定关系与运行时会话一起清，不残留中间态。"""
    agent_id = await _make_agent(engine, user_id)
    ws_id = await _make_workspace(engine, user_id)

    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(WorkspaceAgentProfile(workspace_id=ws_id, agent_profile_id=agent_id))
        s.add(WorkspaceRuntimeSession(workspace_id=ws_id, external_session_id="ext-1"))
        await s.commit()

    async with factory() as s:
        await s.delete(await s.get(Workspace, ws_id))
        await s.commit()

    async with factory() as s:
        assert (
            await s.execute(text("SELECT count(*) FROM workspace_agent_profiles"))
        ).scalar() == 0
        assert (
            await s.execute(text("SELECT count(*) FROM workspace_runtime_sessions"))
        ).scalar() == 0
        # Agent 是用户资产，不该因工作区被删而消失
        assert (await s.execute(text("SELECT count(*) FROM agent_profiles"))).scalar() == 1


async def test_delete_agent_keeps_runtime_session_with_null_agent(engine, user_id):
    """Agent 被删 -> 运行时会话保留（用于排查历史执行），agent_profile_id 置空。"""
    agent_id = await _make_agent(engine, user_id)
    ws_id = await _make_workspace(engine, user_id)

    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(
            WorkspaceRuntimeSession(
                workspace_id=ws_id,
                agent_profile_id=agent_id,
                external_session_id="ext-1",
            )
        )
        await s.commit()

    async with factory() as s:
        await s.delete(await s.get(AgentProfile, agent_id))
        await s.commit()

    async with factory() as s:
        row = (
            await s.execute(text("SELECT agent_profile_id FROM workspace_runtime_sessions"))
        ).scalar()
        assert row is None


async def test_orphan_agent_rejected(engine):
    """Agent 必须挂在真实存在的用户下——证明外键真的生效。"""
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(AgentProfile(owner_id=999, name="孤儿"))
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


# ---------------------------------------------------------------- 枚举 CHECK
async def test_invalid_workspace_status_rejected(engine, user_id):
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(Workspace(owner_id=user_id, name="w", slug="w", status="deleted"))  # type: ignore[arg-type]
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


async def test_invalid_run_mode_rejected(engine, user_id):
    ws_id = await _make_workspace(engine, user_id)
    factory = get_session_factory(engine)
    async with factory() as s:
        s.add(WorkspaceRuntimeSession(workspace_id=ws_id, run_mode="kubernetes"))  # type: ignore[arg-type]
        with pytest.raises(IntegrityError):
            await s.commit()
    await s.rollback()


async def test_enum_values_stored_as_lowercase_value(engine, user_id):
    """枚举必须存 .value（小写）而非 .name（大写），否则与 CHECK 约束对不上。"""
    ws_id = await _make_workspace(engine, user_id, "case-check")
    async with get_session_factory(engine)() as s:
        ws = await s.get(Workspace, ws_id)
        assert ws.status == WorkspaceStatus.ACTIVE

    async with get_session_factory(engine)() as s:
        row = (await s.execute(text("SELECT status FROM workspaces"))).scalar()
        assert row == "active", f"应存小写的 value，实际存了 {row!r}"


# ---------------------------------------------------------------- 续约判定
def test_session_reusable_when_active():
    session = WorkspaceRuntimeSession(status=RuntimeSessionStatus.ACTIVE)
    assert session.is_reusable


def test_session_reusable_when_idle_and_not_expired():
    session = WorkspaceRuntimeSession(
        status=RuntimeSessionStatus.IDLE,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    assert session.is_reusable


def test_session_not_reusable_when_expired():
    session = WorkspaceRuntimeSession(
        status=RuntimeSessionStatus.IDLE,
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    assert not session.is_reusable


def test_session_not_reusable_when_terminated():
    session = WorkspaceRuntimeSession(
        status=RuntimeSessionStatus.TERMINATED,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    assert not session.is_reusable


async def test_session_defaults_to_host_mode(engine, user_id):
    """默认跑 host 模式，与 settings.runner.mode 的默认值一致。"""
    ws_id = await _make_workspace(engine, user_id)
    factory = get_session_factory(engine)
    async with factory() as s:
        session = WorkspaceRuntimeSession(workspace_id=ws_id)
        s.add(session)
        await s.commit()
        assert session.run_mode == RunMode.HOST
        assert session.status == RuntimeSessionStatus.ACTIVE
