"""全局配置：所有可配置项统一从环境变量读取。

设计要点
--------
1. **单一来源**：任何硬编码的端口、超时、密钥都不允许散落在业务代码里，
   一律在这里声明，业务代码只做 `settings.runner.mode` 这样的读取。
2. **环境变量映射**：前缀 `HAPPYCLAW_`，嵌套字段用双下划线 `__` 分隔。
   分组名必须等于字段名本身（是 `DATABASE__`，不是 `DB__`）：

       HAPPYCLAW_APP__PORT=9000            -> settings.app.port
       HAPPYCLAW_SECURITY__SECRET_KEY=x    -> settings.security.secret_key
       HAPPYCLAW_RUNNER__MODE=container    -> settings.runner.mode

3. **列表类型**用 JSON 数组字符串：

       HAPPYCLAW_APP__CORS_ORIGINS=["http://localhost:5173"]

4. **默认值面向本地开发**，环境变量可全量覆盖；生产环境缺关键项会直接报错
   （见 `Settings._validate_production`），避免"忘了配就带个弱默认值上线"。
5. **不自动创建目录**：路径解析是纯计算，`ensure_dirs()` 由应用启动显式调用，
   保证 import 本模块没有任何副作用。

用法
----
    from shared.config import get_settings

    settings = get_settings()          # 进程内单例
    settings.paths.ensure_dirs()       # 仅应用启动时调用一次

分组与 `复现.md` 步骤的对应关系
-------------------------------
    app        -> 步骤 36（FastAPI 主应用）
    paths      -> 步骤 1（目录结构）
    database   -> 步骤 4（数据库连接层）
    security   -> 步骤 10/11/20（密码哈希、Cookie 签名、Provider secrets 加密）
    runner     -> 步骤 26-31（Agent Runner 执行引擎）
    provider   -> 步骤 20-25、30（Provider 选择与容错）
    queue      -> 步骤 32-35（GroupQueue 调度与 Turn 租赁）
    channels   -> 步骤 39-49（IM 渠道接入）
    hardening  -> 步骤 50-53（安全加固）
    web        -> 步骤 54（前端）
    logging    -> 全局
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_PREFIX = "HAPPYCLAW_"
ENV_NESTED_DELIMITER = "__"

# 仓库根目录下的 data/（本文件位于 <root>/shared/shared/config.py）
_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_ROOT = _REPO_ROOT / "data"

# 开发期默认密钥。生产环境必须覆盖，否则启动即失败。
_DEV_SECRET_KEY = "dev-only-insecure-secret-key"

# 七渠道的规范名称（步骤 39-49 实现适配器时使用）
KNOWN_CHANNELS = frozenset(
    {"feishu", "telegram", "qq", "dingtalk", "wechat", "discord", "whatsapp"}
)


class AppConfig(BaseModel):
    """应用自身的基础信息。"""

    name: str = "HappyClaw"
    env: Literal["dev", "test", "prod"] = "dev"
    debug: bool = False
    host: str = "127.0.0.1"
    port: int = 8000
    base_url: str = Field(
        default="http://localhost:8000",
        description="对外可访问地址，用于拼接 IM 渠道的 Webhook 回调 URL",
    )
    cors_origins: list[str] = ["http://localhost:5173"]

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"


class PathsConfig(BaseModel):
    """运行时数据根目录及其派生子目录。

    所有子目录都由 `data_root` 派生，不单独配置，避免出现
    "改了 data_root 但 db 还写老地方" 的不一致。
    """

    data_root: Path = DEFAULT_DATA_ROOT

    @property
    def db_dir(self) -> Path:
        return self.data_root / "db"

    @property
    def workspaces_dir(self) -> Path:
        """工作区文件（隔离边界），每个 Workspace 一个子目录。"""
        return self.data_root / "workspaces"

    @property
    def sessions_dir(self) -> Path:
        return self.data_root / "sessions"

    @property
    def ipc_dir(self) -> Path:
        """主服务与 Runner 交换 ContainerInput / ContainerOutput 的目录。"""
        return self.data_root / "ipc"

    @property
    def keys_dir(self) -> Path:
        """加密密钥（Provider secrets 的 master key），不入库。"""
        return self.data_root / "keys"

    @property
    def logs_dir(self) -> Path:
        return self.data_root / "logs"

    def ensure_dirs(self) -> None:
        """创建全部运行时目录。仅在应用启动时调用一次。"""
        for path in (
            self.data_root,
            self.db_dir,
            self.workspaces_dir,
            self.sessions_dir,
            self.ipc_dir,
            self.keys_dir,
            self.logs_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


class DatabaseConfig(BaseModel):
    """数据库连接。默认 SQLite，可直接换成 PostgreSQL。"""

    url: str | None = Field(
        default=None,
        description="完整连接串；留空则由 driver + paths.db_dir + filename 自动拼装",
    )
    driver: str = "sqlite+aiosqlite"
    filename: str = "happyclaw.db"
    echo: bool = False


class SecurityConfig(BaseModel):
    """认证与加密相关。"""

    secret_key: SecretStr = Field(
        default=SecretStr(_DEV_SECRET_KEY),
        description="Cookie 签名 / 会话令牌密钥，生产环境必须覆盖",
    )
    key_file: Path | None = Field(
        default=None,
        description="Provider secrets 的 AES 主密钥文件；留空则用 paths.keys_dir/master.key",
    )
    password_hash_rounds: int = Field(default=12, ge=4, le=20)
    session_ttl_seconds: int = Field(default=7 * 24 * 3600, gt=0)
    session_cookie_name: str = "happyclaw_session"
    cookie_secure: bool = Field(
        default=False, description="生产环境务必置为 true（仅 HTTPS 传输）"
    )
    cookie_httponly: bool = True
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"

    @property
    def using_dev_secret(self) -> bool:
        return self.secret_key.get_secret_value() == _DEV_SECRET_KEY


class RunnerConfig(BaseModel):
    """Agent Runner 执行引擎（步骤 26-31）。"""

    mode: Literal["host", "container"] = Field(
        default="host", description="host=宿主机子进程，container=Docker 容器"
    )
    python_executable: str = Field(
        default_factory=lambda: sys.executable,
        description="Host 模式下拉起 agent-runner 子进程的解释器",
    )
    default_timeout_seconds: int = Field(default=1800, gt=0, description="单次执行总超时")
    graceful_stop_seconds: int = Field(
        default=10, gt=0, description="超时后先优雅停止，等待这么久再强杀"
    )
    max_concurrent_runs: int = Field(default=4, gt=0)
    warm_idle_ttl_seconds: int = Field(
        default=300, gt=0, description="暖 Runner 空闲超过该时长则回收"
    )
    docker_image: str = "happyclaw/agent-runner:latest"
    docker_network: str = "happyclaw"
    container_memory_limit: str = "2g"
    container_cpu_limit: float = 2.0
    ipc_poll_interval_seconds: float = 0.2


class ProviderConfig(BaseModel):
    """模型供应商选择与容错（步骤 20-25、30）。"""

    selection_strategy: Literal["round_robin", "weighted", "primary_backup"] = "round_robin"
    unhealthy_threshold: int = Field(default=3, gt=0, description="连续失败多少次标记为不健康")
    recovery_cooldown_seconds: int = Field(default=300, gt=0, description="冷却多久后重新尝试")
    request_timeout_seconds: int = 600
    max_retries: int = Field(default=3, ge=0, description="Provider 失败后最多换几个重试")
    retry_on_interactive: bool = Field(
        default=False, description="交互式对话默认不重试，避免重复输出"
    )


class QueueConfig(BaseModel):
    """GroupQueue 调度与 Turn 租赁（步骤 32-35）。"""

    max_concurrent_groups: int = Field(default=8, gt=0, description="不同序列化键可并发的数量")
    max_queue_size: int = Field(default=1000, gt=0)
    turn_lease_ttl_seconds: int = Field(default=300, gt=0, description="租赁过期后自动释放")
    turn_lease_renew_interval_seconds: int = 60


class ChannelsConfig(BaseModel):
    """IM 渠道接入（步骤 39-49）。

    注意：各渠道的 Bot Token 等凭证属于用户级数据，存在数据库的
    channel_accounts 表里，不在这里配置。
    """

    enabled: list[str] = Field(
        default_factory=list, description=f"启用的渠道，可选值：{sorted(KNOWN_CHANNELS)}"
    )
    dedupe_cache_size: int = Field(default=1000, gt=0, description="每渠道的 LRU 去重缓存容量")
    outbox_max_attempts: int = 5
    outbox_retry_base_delay_seconds: float = 2.0
    outbox_poll_interval_seconds: float = 5.0
    webhook_path_prefix: str = "/api/channels"


class HardeningConfig(BaseModel):
    """安全加固（步骤 50-53）。"""

    mount_allowlist: list[str] = Field(
        default_factory=list, description="部署级挂载白名单；留空表示仅允许 data_root 之内"
    )
    blocked_path_patterns: list[str] = [
        ".ssh",
        ".aws",
        ".gnupg",
        ".env",
        "id_rsa",
        "credentials",
    ]
    blocked_absolute_prefixes: list[str] = ["/proc", "/sys", "/dev", "/etc", "/boot"]
    ssrf_block_private_networks: bool = True
    ssrf_allowed_schemes: list[str] = ["http", "https"]
    host_execution_require_admin: bool = Field(
        default=True, description="Host 模式执行前是否实时校验 active admin"
    )


class WebConfig(BaseModel):
    """前端静态资源。

    `dist_dir` 留空时由 backend 用 `web.dist_path()` 自行解析，
    这样 shared 不必依赖 web 包。
    """

    dist_dir: Path | None = None
    dev_server_url: str = "http://localhost:5173"


class LoggingConfig(BaseModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    json_format: bool = False
    file_enabled: bool = True
    filename: str = "happyclaw.log"


class Settings(BaseSettings):
    """根配置对象。各分组可通过环境变量独立覆盖。"""

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter=ENV_NESTED_DELIMITER,
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app: AppConfig = AppConfig()
    paths: PathsConfig = PathsConfig()
    database: DatabaseConfig = DatabaseConfig()
    security: SecurityConfig = SecurityConfig()
    runner: RunnerConfig = RunnerConfig()
    provider: ProviderConfig = ProviderConfig()
    queue: QueueConfig = QueueConfig()
    channels: ChannelsConfig = ChannelsConfig()
    hardening: HardeningConfig = HardeningConfig()
    web: WebConfig = WebConfig()
    logging: LoggingConfig = LoggingConfig()

    @model_validator(mode="after")
    def _derive_dependent_values(self) -> Settings:
        """把依赖其他分组的字段补齐：数据库 URL、密钥文件路径。"""
        if not self.database.url:
            db_path = self.paths.db_dir / self.database.filename
            # 不要对路径做百分号编码：SQLAlchemy 解析 URL 时不对 database 部分解码，
            # 空格若编成 %20，SQLite 会把它当字面量，去创建名为 "Engineering%20version"
            # 的目录（实测踩过）。原始带空格路径经 make_url 解析后可正确落盘。
            self.database.url = f"{self.database.driver}:///{db_path.as_posix()}"

        if self.security.key_file is None:
            self.security.key_file = self.paths.keys_dir / "master.key"

        return self

    @model_validator(mode="after")
    def _validate_production(self) -> Settings:
        """生产环境的关键配置缺失时直接失败，不带弱默认值上线。"""
        if not self.app.is_prod:
            return self

        if self.security.using_dev_secret:
            raise ValueError(
                "生产环境必须设置 HAPPYCLAW_SECURITY__SECRET_KEY，"
                "禁止使用开发默认密钥（否则 Cookie 签名可被伪造）"
            )
        if not self.security.cookie_secure:
            raise ValueError("生产环境必须设置 HAPPYCLAW_SECURITY__COOKIE_SECURE=true")
        return self

    @model_validator(mode="after")
    def _validate_channels(self) -> Settings:
        unknown = sorted(set(self.channels.enabled) - KNOWN_CHANNELS)
        if unknown:
            raise ValueError(f"未知渠道 {unknown}，可选值为 {sorted(KNOWN_CHANNELS)}")
        return self

    def safe_dict(self) -> dict[str, object]:
        """导出用于日志/诊断的配置快照，敏感字段自动脱敏。"""
        data = self.model_dump(mode="json")
        security = data.get("security", {})
        if isinstance(security, dict) and "secret_key" in security:
            security["secret_key"] = "***"
        return data


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程内单例。测试或热重载时用 `reload_settings()` 失效。"""
    return Settings()


def reload_settings() -> None:
    """丢弃缓存的配置（改了环境变量后需要重新读取时调用）。"""
    get_settings.cache_clear()
