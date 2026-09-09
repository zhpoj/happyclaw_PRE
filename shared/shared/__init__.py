"""HappyClaw 共享包。

只放"三端都要用、且不包含业务逻辑"的内容：
    protocol -> ContainerInput / ContainerOutput 等跨进程数据结构
    constants -> 渠道名、消息状态、执行模式等枚举与常量
    其他通用工具（JID 解析、路径安全等）

注意：不要在这里引入 FastAPI / SQLAlchemy 等重依赖，agent_runner 需要保持轻量。
"""

__version__ = "0.1.0"
