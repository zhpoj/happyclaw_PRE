"""数据库连接层。

对外只需要记三个入口：
    get_engine()           -> 进程内共享的异步引擎
    get_session_factory()  -> 会话工厂
    get_db()               -> FastAPI 依赖项，每个请求一个会话

模型从 `backend.db.models` 或直接 `from backend.db import User` 导入。

建表用 `init_db()`，模型继承 `Base`。

本模块会导入 `models` 包，因此只要 `import backend.db`，全部模型就已注册到
`Base.metadata`，`init_db()` 一定能建出完整表结构。
若改成按需导入（只 import 用到的模型），极易出现"某个模块忘了 import、
那几张表就静默缺失"的事故——生产环境往往到运行到一半才暴露。
"""

from . import models  # noqa: F401  # 注册全部模型到 Base.metadata
from .base import NAMING_CONVENTION, Base, TimestampMixin
from .models import (
    AgentProfile,
    AuthAuditLog,
    AuthEvent,
    InviteCode,
    RunMode,
    RuntimeSessionStatus,
    User,
    UserRole,
    UserSession,
    UserStatus,
    Workspace,
    WorkspaceAgentProfile,
    WorkspaceRuntimeSession,
    WorkspaceStatus,
)
from .session import (
    check_connection,
    create_engine,
    dispose_engine,
    get_db,
    get_engine,
    get_session_factory,
    init_db,
)

__all__ = [
    "NAMING_CONVENTION",
    "AgentProfile",
    "AuthAuditLog",
    "AuthEvent",
    "Base",
    "InviteCode",
    "RunMode",
    "RuntimeSessionStatus",
    "TimestampMixin",
    "User",
    "UserRole",
    "UserSession",
    "UserStatus",
    "Workspace",
    "WorkspaceAgentProfile",
    "WorkspaceRuntimeSession",
    "WorkspaceStatus",
    "check_connection",
    "create_engine",
    "dispose_engine",
    "get_db",
    "get_engine",
    "get_session_factory",
    "init_db",
    "models",
]
