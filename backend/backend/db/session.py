"""数据库连接层：异步引擎、会话工厂、依赖注入用的 get_db。

为什么用异步
------------
HappyClaw 有大量并发 IO（等模型 API 响应、等 IM Webhook、等 WebSocket 消息）。
同步驱动下每个等待都会占住一个线程，异步则在等待期间让出事件循环。

SQLite 的三个坑，都在这里处理掉了
--------------------------------
1. **外键约束默认是关的**：SQLite 出于兼容历史默认 `PRAGMA foreign_keys=OFF`，
   不打开的话步骤 5-9 建的几十个外键形同虚设，脏数据能随意写入。
2. **并发写会直接报 "database is locked"**：默认 `busy_timeout=0`，
   一个连接在写、另一个连接立刻失败而不是等待。
3. **默认回滚日志模式读写互斥**：改为 WAL 后读写可并发，这是 SQLite 上最有效的并发优化。

另外文件型 SQLite 的父目录必须提前存在，否则报 "unable to open database file"，
这里在引擎创建前自动创建，避免调用方各自处理。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from shared.config import Settings, get_settings

from .base import Base

# 单位毫秒：写锁冲突时最多等待这么久再抛错，而不是立刻失败
_SQLITE_BUSY_TIMEOUT_MS = 5000


def _register_sqlite_pragmas(engine: AsyncEngine) -> None:
    """为每个新建的底层连接设置 PRAGMA。

    事件监听必须挂在 `sync_engine` 上（异步引擎是同步引擎的包装），
    回调里拿到的是 aiosqlite 的 DBAPI 连接。
    """
    if engine.dialect.name != "sqlite":
        return

    @event.listens_for(engine.sync_engine, "connect")
    def _apply_pragmas(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}")
            # WAL 模式下 NORMAL 已保证崩溃安全，且比 FULL 快很多
            cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


def _ensure_parent_dir(url: str) -> None:
    """文件型 SQLite 的父目录不存在时创建之。内存库无路径，直接跳过。"""
    if "sqlite" not in url or ":memory:" in url or "mode=memory" in url:
        return

    # sqlite+aiosqlite:///relative/path.db  -> 取 :/// 之后的路径部分
    _, _, path_part = url.partition("///")
    if not path_part:
        return

    # 去掉 query string（如 ?check_same_thread=0）
    raw_path = path_part.split("?", 1)[0]
    if not raw_path:
        return

    Path(raw_path).expanduser().parent.mkdir(parents=True, exist_ok=True)


def create_engine(
    url: str,
    *,
    echo: bool = False,
    in_memory: bool = False,
    **kwargs: Any,
) -> AsyncEngine:
    """根据 URL 创建异步引擎。

    `in_memory=True` 时强制使用 `StaticPool`：内存数据库每个新连接都是全新的空库，
    必须让所有连接复用同一个连接对象，否则建的表在下一个连接里就消失了。
    """
    _ensure_parent_dir(url)

    if in_memory:
        kwargs.setdefault("poolclass", StaticPool)
        kwargs.setdefault("connect_args", {"check_same_thread": False})

    engine = create_async_engine(url, echo=echo, **kwargs)
    _register_sqlite_pragmas(engine)
    return engine


@lru_cache(maxsize=1)
def get_engine(settings: Settings | None = None) -> AsyncEngine:
    """进程内共享的异步引擎（单例）。

    显式传 settings 主要用于测试；生产代码直接 `get_engine()` 即可。
    """
    settings = settings or get_settings()
    url = settings.database.url
    if not url:  # pragma: no cover - 配置层已保证非空
        raise RuntimeError("database.url 未配置")

    in_memory = ":memory:" in url or "mode=memory" in url
    return create_engine(url, echo=settings.database.echo, in_memory=in_memory)


@lru_cache(maxsize=8)
def get_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """会话工厂。

    `expire_on_commit=False` 很重要：默认行为会在 commit 后让所有属性失效，
    之后读取任一字段都要重新发一条 SQL；在 async 环境里这会触发隐式 IO，
    而此时往往已经出了会话作用域，直接抛 `MissingGreenlet` 或 `DetachedInstanceError`。
    """
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖项：每个请求一个会话，结束自动提交，异常自动回滚。

    用法（步骤 12 起各路由会大量使用）：

        @router.get("/items")
        async def list_items(db: AsyncSession = Depends(get_db)):
            ...
    """
    factory = get_session_factory(get_engine())
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        else:
            await session.commit()


async def init_db(engine: AsyncEngine | None = None) -> None:
    """建表。步骤 5-9 定完模型后调用；现在调用则不会建任何表。

    注意：必须先把定义模型的模块 import 进来，`Base.metadata` 才知道有哪些表。
    """
    engine = engine or get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def check_connection(engine: AsyncEngine | None = None) -> bool:
    """连通性自检，用于启动健康检查与测试。"""
    engine = engine or get_engine()
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception:
        return False
    return True


async def dispose_engine() -> None:
    """关闭引擎并清空单例缓存（应用关闭 / 测试切换配置时调用）。"""
    engine = get_engine()
    await engine.dispose()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
