"""核心产品模型（步骤 6）：Agent、工作区、绑定关系、运行时会话。

三层结构：

    agent_profiles              一个"什么样的 Agent"（身份与配置，可复用）
          ↑ 绑定
    workspaces                  一个"在哪里干活"（文件隔离边界，每个一个目录）
          ↑ 运行
    workspace_runtime_sessions  一次"跑起来的实例"（保存续约状态）

刻意把"配置"和"运行实例"分开：改 Agent 配置不该影响正在跑的会话，
会话持有自己的运行时状态（外部 session id、pid、容器 id），重启后能续上。

与步骤 5 的 users 表通过 owner_id 关联：
    users --CASCADE--> agent_profiles / workspaces

两个关键决定：

1. **workspaces 存 slug 而不是绝对路径**。目录 = paths.workspaces_dir / slug。
   绝对路径依赖部署当时的数据根目录，换台机器或改了 data_root 就全失效；
   存 slug 则路径永远由当前配置推导出来。

2. **用户删除时 Agent 与工作区一起删（CASCADE）**。它们是用户私有资产，
   留成孤儿记录既无意义又占磁盘（工作区目录还在）。绑定关系与运行时会话
   则随各自的父级级联，形成一条完整的清理链，不残留中间态。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import Base, TimestampMixin, enum_check, enum_column
from .user import User


class WorkspaceStatus(StrEnum):
    """工作区状态。步骤 33 准入控制会拦截 archived 工作区的消息。"""

    ACTIVE = "active"        # 正常可用
    ARCHIVED = "archived"    # 已归档，保留文件但不再接受新消息


class RuntimeSessionStatus(StrEnum):
    """运行时会话状态。步骤 26-31 Runner 生命周期管理据此流转。"""

    ACTIVE = "active"        # 正在执行或已就绪
    IDLE = "idle"            # 空闲但可复用（暖 Runner，见 runner.warm_idle_ttl_seconds）
    EXPIRED = "expired"      # 超过空闲时间被回收
    TERMINATED = "terminated"  # 主动终止或异常退出


class RunMode(StrEnum):
    """Runner 执行模式，取值与 `settings.runner.mode` 保持一致。"""

    HOST = "host"            # 宿主机子进程
    CONTAINER = "container"  # Docker 容器


class AgentProfile(Base, TimestampMixin):
    """Agent 身份配置：一个可复用的"人设 + 能力 + 模型参数"组合。

    配置本身不绑定任何工作区，通过 workspace_agent_profiles 挂到具体工作区上，
    这样一个 Agent 可以同时服务多个工作区。
    """

    __tablename__ = "agent_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)

    # 系统提示词是 Agent 的核心，可能很长，用 Text 而非 String
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 模型相关：模型名、temperature、max_tokens 等，用 JSON 存以免频繁改表
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    model_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # 允许使用的工具列表（None 表示不限制），步骤 26-31 Runner 据此裁剪能力
    allowed_tools: Mapped[list | None] = mapped_column(JSON, nullable=True)

    # 单次执行的超时覆盖，空则用 settings.runner.default_timeout_seconds
    timeout_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)

    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    owner: Mapped[User] = relationship()
    workspaces: Mapped[list[WorkspaceAgentProfile]] = relationship(
        back_populates="agent_profile", cascade="all, delete-orphan"
    )

    __table_args__ = (
        # 同一个用户名下不能有重名 Agent（不同用户之间允许重名）
        Index("ix_agent_profiles_owner_name", "owner_id", "name", unique=True),
    )


class Workspace(Base, TimestampMixin):
    """工作区：文件隔离的边界，每个工作区对应 data/workspaces 下的一个子目录。"""

    __tablename__ = "workspaces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # 目录名。真实路径 = settings.paths.workspaces_dir / slug，运行时拼装。
    # 存绝对路径的话，换机器或改 data_root 后全部失效，且无法迁移。
    slug: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)

    status: Mapped[WorkspaceStatus] = mapped_column(
        enum_column(WorkspaceStatus, "workspace_status"),
        default=WorkspaceStatus.ACTIVE,
        nullable=False,
    )

    # 该工作区默认用哪个 Agent（不设则调用时必须显式指定）
    default_agent_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_profiles.id", ondelete="SET NULL"), nullable=True
    )

    owner: Mapped[User] = relationship()
    default_agent_profile: Mapped[AgentProfile | None] = relationship(
        foreign_keys=[default_agent_profile_id]
    )
    agent_bindings: Mapped[list[WorkspaceAgentProfile]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    runtime_sessions: Mapped[list[WorkspaceRuntimeSession]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )

    __table_args__ = (
        enum_check("status", WorkspaceStatus),
        # 列出某用户的工作区时按状态过滤（步骤 33 只放行 active）
        Index("ix_workspaces_owner_status", "owner_id", "status"),
    )


class WorkspaceAgentProfile(Base, TimestampMixin):
    """工作区与 Agent 的绑定关系（多对多，且绑定上可带覆盖配置）。"""

    __tablename__ = "workspace_agent_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent_profile_id: Mapped[int] = mapped_column(
        ForeignKey("agent_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # 绑定级覆盖：同一个 Agent 在不同工作区可以有不同行为（如补充项目专属提示词）
    config_override: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # 一个工作区内可以同时挂多个 Agent，标记其中哪个是默认
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    workspace: Mapped[Workspace] = relationship(back_populates="agent_bindings")
    agent_profile: Mapped[AgentProfile] = relationship(back_populates="workspaces")

    __table_args__ = (
        # 同一个 Agent 不能重复挂到同一个工作区，否则调用时会歧义
        Index(
            "uq_workspace_agent_profiles_pair",
            "workspace_id",
            "agent_profile_id",
            unique=True,
        ),
    )


class WorkspaceRuntimeSession(Base, TimestampMixin):
    """运行时会话：一次真正跑起来的执行实例，保存"续约"所需的状态。

    这是 `claude -r <session_id>` 能接着上一轮对话的关键——
    external_session_id 存的就是 Runner 侧的会话标识。
    """

    __tablename__ = "workspace_runtime_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Agent 被删除时会话记录仍保留（用于排查历史执行），故 SET NULL
    agent_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_profiles.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Runner 侧的会话标识（如 Claude Code 的 session id），用于续约
    external_session_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True, unique=True
    )

    status: Mapped[RuntimeSessionStatus] = mapped_column(
        enum_column(RuntimeSessionStatus, "runtime_session_status"),
        default=RuntimeSessionStatus.ACTIVE,
        nullable=False,
    )
    run_mode: Mapped[RunMode] = mapped_column(
        enum_column(RunMode, "run_mode"), default=RunMode.HOST, nullable=False
    )

    # 进程标识：host 模式存 pid，container 模式存容器 id，便于超时后强杀
    process_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    container_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # 最近一次活动与过期时间（暖 Runner 回收依据：
    # 空闲超过 settings.runner.warm_idle_ttl_seconds 则回收）
    last_active_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Runner 返回的元数据（版本号、模型、token 用量等），结构不固定故用 JSON
    runtime_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    workspace: Mapped[Workspace] = relationship(back_populates="runtime_sessions")
    agent_profile: Mapped[AgentProfile | None] = relationship()

    __table_args__ = (
        enum_check("status", RuntimeSessionStatus),
        enum_check("run_mode", RunMode),
        # 找"能复用的活跃会话"：按工作区 + 状态查，是最频繁的查询路径
        Index("ix_runtime_sessions_workspace_status", "workspace_id", "status"),
        # 回收过期会话：定期扫 expires_at
        Index("ix_runtime_sessions_expires_at", "expires_at"),
    )

    @property
    def is_reusable(self) -> bool:
        """是否可续约：仍活跃，或空闲但未过期。"""
        if self.status not in (RuntimeSessionStatus.ACTIVE, RuntimeSessionStatus.IDLE):
            return False
        if self.expires_at is None:
            return True
        # SQLite 的 now() 是 UTC 且不带时区标记，读取时统一按 UTC 处理
        now = datetime.now(self.expires_at.tzinfo)
        return self.expires_at > now
