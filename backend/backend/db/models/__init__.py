"""ORM 模型定义。

按 `复现.md` 的步骤分组，一个步骤（或一组相关表）一个模块：

    user.py   -> 步骤 5：users / user_sessions / invite_codes / auth_audit_log
    agent.py  -> 步骤 6：agent_profiles / workspaces /
                         workspace_agent_profiles / workspace_runtime_sessions

后续步骤会追加 provider.py（步骤 7）、message.py（步骤 8）、
billing.py（步骤 9）。

导入本包即等价于注册全部模型到 `Base.metadata`，
这是 `init_db()` 能建出完整表结构的前提。
"""

from .agent import (
    AgentProfile,
    RunMode,
    RuntimeSessionStatus,
    Workspace,
    WorkspaceAgentProfile,
    WorkspaceRuntimeSession,
    WorkspaceStatus,
)
from .user import (
    AuthAuditLog,
    AuthEvent,
    InviteCode,
    User,
    UserRole,
    UserSession,
    UserStatus,
)

__all__ = [
    "AgentProfile",
    "AuthAuditLog",
    "AuthEvent",
    "InviteCode",
    "RunMode",
    "RuntimeSessionStatus",
    "User",
    "UserRole",
    "UserSession",
    "UserStatus",
    "Workspace",
    "WorkspaceAgentProfile",
    "WorkspaceRuntimeSession",
    "WorkspaceStatus",
]
