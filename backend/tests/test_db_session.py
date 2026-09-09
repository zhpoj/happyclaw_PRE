"""数据库连接层测试。

重点验证几件"配错了不报错、但会静默出问题"的事：
SQLite 外键默认关闭、内存库必须复用连接、commit 后属性失效导致 async 下抛错。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import ForeignKey, Integer, String, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.schema import MetaData

from backend.db import (
    NAMING_CONVENTION,
    check_connection,
    create_engine,
    dispose_engine,
    get_db,
    get_engine,
    get_session_factory,
)
from backend.db import session as session_module

MEMORY_URL = "sqlite+aiosqlite:///:memory:"


# ---------------------------------------------------------------- 测试用模型
# 仅为验证连接层行为（建表、外键、命名约定）。放在独立的 DeclarativeBase 上，
# 避免注册进业务 Base.metadata，否则会污染步骤 5 的真实表结构。
# 复用业务的命名约定，让命名约定测试仍可断言约束名格式。
class _TestBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class _Author(_TestBase):
    __tablename__ = "test_authors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False)


class _Book(_TestBase):
    __tablename__ = "test_books"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    author_id: Mapped[int] = mapped_column(ForeignKey("test_authors.id"), nullable=False)


# ---------------------------------------------------------------- fixtures
@pytest.fixture
async def memory_engine():
    """每个用例一个全新的内存库，用完即弃。"""
    engine = create_engine(MEMORY_URL, in_memory=True)
    yield engine
    await engine.dispose()


@pytest.fixture
async def initialized_engine():
    """内存库 + 已建占位表（用独立 _TestBase，不污染业务表）。"""
    engine = create_engine(MEMORY_URL, in_memory=True)
    async with engine.begin() as conn:
        await conn.run_sync(_TestBase.metadata.create_all)
    yield engine
    await engine.dispose()


async def _author_names(engine) -> list[str]:
    """读取 test_authors 表全部姓名，用于验证提交/回滚结果。"""
    factory = get_session_factory(engine)
    async with factory() as session:
        result = await session.execute(text("SELECT name FROM test_authors"))
        return list(result.scalars().all())


# ---------------------------------------------------------------- 引擎
async def test_memory_engine_connects():
    engine = create_engine(MEMORY_URL, in_memory=True)
    try:
        assert await check_connection(engine) is True
    finally:
        await engine.dispose()


async def test_memory_engine_reuses_single_connection():
    """内存库每个新连接都是空库，必须靠 StaticPool 复用同一个连接。"""
    engine = create_engine(MEMORY_URL, in_memory=True)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("CREATE TABLE t (id INTEGER)"))
            await conn.commit()

        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT count(*) FROM sqlite_master WHERE name='t'")
            )
            assert result.scalar() == 1, "表应仍在，说明连接被复用了"
    finally:
        await engine.dispose()


async def test_file_engine_creates_missing_parent_dir(tmp_path: Path):
    """文件库的父目录不存在时要自动创建，否则报 unable to open database file。"""
    db_path = tmp_path / "nested" / "deeper" / "hc.db"
    engine = create_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        assert await check_connection(engine) is True
        assert db_path.parent.is_dir()
    finally:
        await engine.dispose()


async def test_file_engine_writes_to_exact_path_with_spaces(tmp_path: Path):
    """路径含空格时，数据库必须落在字面路径上，而不是被编码成 %20 目录。

    这是真实踩过的坑：对 URL 做百分号编码后，SQLite 创建了名为
    "Engineering%20version" 的目录，数据全落在错误位置且无任何报错。
    因此这里断言的必须是"文件真的出现在预期路径"，而非仅仅"连得上"。
    """
    db_path = tmp_path / "Engineering version" / "hc.db"
    engine = create_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        assert await check_connection(engine) is True

        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE t (id INTEGER)"))
            await conn.execute(text("INSERT INTO t (id) VALUES (1)"))

        assert db_path.exists(), f"数据库应落在 {db_path}，实际未创建"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------- PRAGMA
async def test_foreign_keys_pragma_is_enabled(memory_engine):
    """SQLite 默认关闭外键，不开则步骤 5-9 的所有外键形同虚设。"""
    async with memory_engine.connect() as conn:
        result = await conn.execute(text("PRAGMA foreign_keys"))
        assert result.scalar() == 1


async def test_journal_mode_is_wal_for_file_db(tmp_path: Path):
    """WAL 让读与写可以并发，是 SQLite 上最有效的并发优化。"""
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wal.db').as_posix()}")
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text("PRAGMA journal_mode"))
            assert result.scalar() == "wal"
    finally:
        await engine.dispose()


async def test_busy_timeout_is_set(memory_engine):
    """默认为 0 时并发写会立刻失败，而不是等待。"""
    async with memory_engine.connect() as conn:
        result = await conn.execute(text("PRAGMA busy_timeout"))
        assert result.scalar() == 5000


# ---------------------------------------------------------------- 建表 / 外键
async def test_init_db_creates_tables(initialized_engine):
    async with initialized_engine.connect() as conn:
        tables = await conn.run_sync(lambda sync_conn: inspect(sync_conn).get_table_names())

    assert "test_authors" in tables
    assert "test_books" in tables


async def test_foreign_key_constraint_is_actually_enforced(initialized_engine):
    """插入一条指向不存在作者的书必须报错——证明 PRAGMA 真的生效了。"""
    factory = get_session_factory(initialized_engine)

    async with factory() as session:
        session.add(_Book(title="无人认领的书", author_id=999))
        with pytest.raises(IntegrityError):
            await session.commit()
        await session.rollback()


async def test_naming_convention_is_applied(initialized_engine):
    """约束名必须可预测，否则后续无法写 Alembic 迁移去 drop 它。"""
    async with initialized_engine.connect() as conn:
        fks = await conn.run_sync(
            lambda sync_conn: inspect(sync_conn).get_foreign_keys("test_books")
        )

    assert fks, "test_books 应存在外键"
    assert fks[0]["name"] == "fk_test_books_author_id_test_authors"


# ---------------------------------------------------------------- 会话语义
async def test_committed_object_is_readable_after_commit(initialized_engine):
    """expire_on_commit=False：commit 后仍能读属性，不会触发 async 下的隐式 IO 报错。"""
    factory = get_session_factory(initialized_engine)

    async with factory() as session:
        author = _Author(name="鲁迅")
        session.add(author)
        await session.commit()
        # 若开了 expire_on_commit，这一行会抛 DetachedInstanceError / MissingGreenlet
        assert author.name == "鲁迅"


async def test_get_db_commits_on_success(initialized_engine, monkeypatch):
    monkeypatch.setattr(session_module, "get_engine", lambda *a, **k: initialized_engine)
    session_module.get_session_factory.cache_clear()

    gen = get_db()
    session = await anext(gen)
    session.add(_Author(name="提交成功"))

    with pytest.raises(StopAsyncIteration):  # 生成器正常结束即触发 commit
        await anext(gen)

    assert await _author_names(initialized_engine) == ["提交成功"]


async def test_get_db_rolls_back_on_exception(initialized_engine, monkeypatch):
    monkeypatch.setattr(session_module, "get_engine", lambda *a, **k: initialized_engine)
    session_module.get_session_factory.cache_clear()

    gen = get_db()
    session = await anext(gen)
    session.add(_Author(name="应当回滚"))

    with pytest.raises(RuntimeError, match="boom"):
        await gen.athrow(RuntimeError("boom"))

    assert await _author_names(initialized_engine) == []


# ---------------------------------------------------------------- 健康检查 / 单例
async def test_check_connection_returns_false_when_unusable(tmp_path: Path):
    """数据库文件所在位置是个目录而非文件，SQLite 必然打不开。

    注意不能靠"路径不存在"来构造失败——连接层会自动创建父目录，那是设计如此。
    """
    not_a_file = tmp_path / "not_a_file"
    not_a_file.mkdir()

    engine = create_engine(f"sqlite+aiosqlite:///{not_a_file.as_posix()}")
    try:
        assert await check_connection(engine) is False
    finally:
        await engine.dispose()


async def test_get_engine_is_singleton():
    engine_a = get_engine()
    engine_b = get_engine()
    assert engine_a is engine_b


async def test_dispose_engine_clears_cache():
    first = get_engine()
    await dispose_engine()
    second = get_engine()
    assert first is not second
    await second.dispose()
