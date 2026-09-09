"""HappyClaw 后端主服务。

分层（自下而上）：
    db        -> 数据库连接与模型
    security  -> 密码哈希、Cookie 签名、加密、权限
    services  -> 业务逻辑（Agent / Workspace / Provider / 渠道 / 消息）
    api       -> FastAPI 路由与 WebSocket
    main      -> 应用装配入口
"""

__version__ = "0.1.0"
