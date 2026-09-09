"""ORM 模型基类。

`Base` 是步骤 5-9 全部数据表的公共基类，单独放在这里，
让连接层（session.py）和模型层互不循环依赖。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, Enum, MetaData, column, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# 约束命名约定。
#
# 不显式指定的话，SQLite/PostgreSQL 会给外键、唯一约束、索引自动生成不可预测的名字，
# 后果是后续无法编写 Alembic 迁移（没法引用一个名字未知的约束去 drop 它）。
# 这里采用 SQLAlchemy 官方推荐的约定，一次性定死命名规则。
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """所有 ORM 模型继承此基类。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """为表补充 created_at / updated_at。

    `server_default` 让时间戳由数据库生成，避免应用服务器之间时钟不一致。
    SQLite 上 `func.now()` 产出 UTC 的 `CURRENT_TIMESTAMP`（不带时区标记），
    读取时按 UTC 处理即可，与 PostgreSQL 的 timestamptz 行为保持一致。
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


# ---------------------------------------------------------------- 枚举辅助
# 步骤 5-9 有十几个枚举列，统一由这两个函数生成，避免每份模型文件各写一遍。
#
# SQLite 没有原生枚举类型，SQLAlchemy 的 Enum(native_enum=False) 会退化成 VARCHAR，
# 但有两个必须手动补掉的坑，否则都会静默出错，见下面两个函数各自的说明。
def enum_column(
    python_enum: type[StrEnum],
    name: str,
    *,
    length: int = 32,
) -> Enum:
    """生成枚举列类型。

    坑一：SQLAlchemy 默认把枚举的 `.name` 存进数据库（如 "MEMBER"），
    而不是 `.value`（如 "member"）。一旦下面 enum_check 里按 value 写死校验值，
    合法记录就会全部插不进去。values_callable 强制改用 value 存储与比较。
    """
    return Enum(
        python_enum,
        name=name,
        native_enum=False,
        length=length,
        values_callable=lambda obj: [e.value for e in obj],
    )


def enum_check(col_name: str, python_enum: type[StrEnum]) -> CheckConstraint:
    """为枚举列生成 CHECK 约束，加到该表的 `__table_args__` 里。

    坑二：native_enum=False 并不会自动生成 CHECK 约束，只在 Python 侧校验。
    绕过 ORM 直接写库时，非法值（如 role="superuser"）能顺利落库且不报错。
    补上 CHECK 后由数据库把关。

    用 `column(col_name).in_(...)` 而不是 `text("col IN (...)")`：
    text 表达式在 CHECK 上下文里会被 SQLAlchemy 编译错，导致连合法值也被拒。
    """
    return CheckConstraint(
        column(col_name).in_([e.value for e in python_enum]),
        name=f"ck_{col_name}",
    )
