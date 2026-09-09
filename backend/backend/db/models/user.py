"""用户相关表（步骤 5）：用户、登录会话、邀请码、认证审计日志。

设计上刻意为后续步骤留的位置：

    users.role            -> 步骤 13 权限中间件据此判断 manage_system_config 等权限
    users.status          -> 步骤 33 准入控制据此拦截 inactive 用户
    user_sessions.*       -> 步骤 11 Cookie 签名、步骤 12 认证中间件
    invite_codes.*        -> 步骤 14 注册接口（是否开放注册由邀请码控制）
    auth_audit_log.*      -> 步骤 14 各认证端点写入

两个安全上的关键决定：

1. **会话只存 token 的哈希，不存明文**。数据库被拖库时，攻击者拿到哈希也无法
   冒充登录（无法反推出 Cookie 里的原始 token）。
2. **审计日志的外键用 SET NULL 而非 CASCADE**。合规要求审计记录不可被抹除——
   用户注销后，他做过什么仍要可查；而登录会话则相反，用户没了会话必须立刻失效。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import Base, TimestampMixin, enum_check, enum_column


class UserRole(StrEnum):
    """用户角色。步骤 13 的权限中间件据此判断权限。"""

    OWNER = "owner"          # 系统唯一超管，拥有全部权限且不可被删除
    ADMIN = "admin"          # 管理员，可管理用户与系统配置
    MEMBER = "member"        # 普通成员，仅能操作自己的资源


class UserStatus(StrEnum):
    """用户状态。步骤 33 准入控制据此决定是否放行。"""

    ACTIVE = "active"        # 正常
    INVITED = "invited"      # 已发邀请码，尚未完成注册
    SUSPENDED = "suspended"  # 被停用，禁止登录


class AuthEvent(StrEnum):
    """认证审计事件类型。步骤 14 的认证端点写入。"""

    REGISTER = "register"
    LOGIN_SUCCESS = "login_success"
    LOGIN_FAILED = "login_failed"
    LOGOUT = "logout"
    PASSWORD_CHANGED = "password_changed"
    SESSION_REVOKED = "session_revoked"
    TOKEN_INVALID = "token_invalid"


# 枚举列统一由 base.enum_column / base.enum_check 生成（两个坑见 base.py 的说明）
class User(Base, TimestampMixin):
    """用户基本信息。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # 登录标识二选一：邮箱或用户名，都建唯一索引防重复注册
    email: Mapped[str | None] = mapped_column(String(255), nullable=True, unique=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)

    # 字段名带 hashed_ 前缀：提醒调用方这里存的是哈希，绝不是明文密码
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(128), nullable=True)

    role: Mapped[UserRole] = mapped_column(
        enum_column(UserRole, "user_role"), default=UserRole.MEMBER, nullable=False
    )
    status: Mapped[UserStatus] = mapped_column(
        enum_column(UserStatus, "user_status"), default=UserStatus.ACTIVE, nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    sessions: Mapped[list[UserSession]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    audit_logs: Mapped[list[AuthAuditLog]] = relationship(back_populates="user")
    issued_invites: Mapped[list[InviteCode]] = relationship(
        back_populates="created_by_user",
        foreign_keys="InviteCode.created_by",
    )

    # email / username 的单列唯一索引由列级 unique=True + naming_convention 生成
    # （uq_users_email / uq_users_username），此处不再重复声明，否则同名索引冲突。
    # role / status 的 CHECK 约束确保非法枚举值在写入时即被拒绝。
    __table_args__ = (
        enum_check("role", UserRole),
        enum_check("status", UserStatus),
    )

    @property
    def is_admin(self) -> bool:
        """步骤 50 的 Host 执行权限检查会用到。"""
        return self.role in (UserRole.OWNER, UserRole.ADMIN)


class UserSession(Base, TimestampMixin):
    """登录会话。步骤 11-12 的 Cookie 认证依赖此表。"""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # 存 SHA-256 哈希而非明文 token：库被拖走也无法反推出 Cookie 值
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)

    user: Mapped[User] = relationship(back_populates="sessions")

    __table_args__ = (
        # 列出某用户全部有效会话（步骤 14 的"列出会话"接口）。
        # expires_at / user_id 的单列索引由列级 index=True 自动生成，
        # 这里不重复声明，否则触发 "index already exists"。
        Index("ix_user_sessions_user_revoked", "user_id", "revoked_at"),
    )

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None


class InviteCode(Base, TimestampMixin):
    """邀请码。步骤 14 注册接口据此控制是否开放注册。"""

    __tablename__ = "invite_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)

    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    used_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    max_uses: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    used_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_by_user: Mapped[User | None] = relationship(
        back_populates="issued_invites", foreign_keys=[created_by]
    )

    __table_args__ = (
        # code 的唯一索引由列级 unique=True 生成（uq_invite_codes_code）
        Index("ix_invite_codes_expires_at", "expires_at"),
    )

    @property
    def is_exhausted(self) -> bool:
        return self.used_count >= self.max_uses


class AuthAuditLog(Base, TimestampMixin):
    """认证审计日志。合规要求：记录谁在什么时候做了什么。"""

    __tablename__ = "auth_audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # 登录失败时往往没有有效用户身份，故可空；
    # 且用 SET NULL——用户注销后审计记录仍须保留。
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # 登录失败时记录尝试用的标识，便于排查撞库
    attempted_identity: Mapped[str | None] = mapped_column(String(255), nullable=True)

    event: Mapped[AuthEvent] = mapped_column(
        enum_column(AuthEvent, "auth_event"), nullable=False
    )

    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    user: Mapped[User | None] = relationship(back_populates="audit_logs")

    __table_args__ = (
        # 查某用户的审计历史：按用户 + 时间倒序
        Index("ix_auth_audit_log_user_created", "user_id", "created_at"),
        # 全局审计流水：按时间倒序
        Index("ix_auth_audit_log_created_at", "created_at"),
        # event 的 CHECK 约束：非法审计事件写入即被拒绝
        enum_check("event", AuthEvent),
    )
