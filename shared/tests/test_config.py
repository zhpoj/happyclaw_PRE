"""配置模块测试：默认值、环境变量覆盖、派生字段、生产环境校验。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from shared.config import Settings, get_settings, reload_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    """每个用例都从干净的环境变量出发，避免相互污染。"""
    for key in list(os.environ):
        if key.startswith("HAPPYCLAW_"):
            monkeypatch.delenv(key, raising=False)
    reload_settings()
    yield
    reload_settings()


def _build(**env: str) -> Settings:
    """按给定环境变量构造配置（禁用 .env 文件，保证测试确定性）。"""
    for key, value in env.items():
        os.environ[f"HAPPYCLAW_{key}"] = value
    try:
        return Settings(_env_file=None)
    finally:
        for key in env:
            os.environ.pop(f"HAPPYCLAW_{key}", None)


def test_defaults_are_usable_without_any_env():
    settings = Settings(_env_file=None)

    assert settings.app.port == 8000
    assert settings.app.env == "dev"
    assert settings.runner.mode == "host"
    assert settings.database.driver == "sqlite+aiosqlite"
    assert settings.channels.enabled == []


def test_nested_env_override():
    settings = _build(APP__PORT="9000", RUNNER__MODE="container", DATABASE__ECHO="true")

    assert settings.app.port == 9000
    assert settings.runner.mode == "container"
    assert settings.database.echo is True


def test_list_field_accepts_json_array():
    settings = _build(APP__CORS_ORIGINS='["http://a", "http://b"]')

    assert settings.app.cors_origins == ["http://a", "http://b"]


def test_paths_derive_from_data_root(tmp_path: Path):
    settings = _build(PATHS__DATA_ROOT=str(tmp_path))

    assert settings.paths.db_dir == tmp_path / "db"
    assert settings.paths.workspaces_dir == tmp_path / "workspaces"
    assert settings.paths.keys_dir == tmp_path / "keys"


def test_database_url_is_derived_from_paths(tmp_path: Path):
    settings = _build(PATHS__DATA_ROOT=str(tmp_path), DATABASE__FILENAME="hc.db")

    assert settings.database.url is not None
    assert settings.database.url.startswith("sqlite+aiosqlite:///")
    assert (tmp_path / "db" / "hc.db").as_posix() in settings.database.url


def test_database_url_keeps_spaces_unencoded(tmp_path: Path):
    """路径带空格时 URL 必须保留原始空格，不能百分号编码。

    SQLAlchemy 解析 URL 时不对 database 部分做 percent-decoding：若把空格编成 %20，
    SQLite 会把它当字面量目录名，实际创建出 "Engineering%20version" 目录，
    数据库就此落到错误位置且不报任何错。这里锁住"不编码"这个正确行为。
    """
    root = tmp_path / "Engineering version"
    settings = _build(PATHS__DATA_ROOT=str(root))

    assert settings.database.url is not None
    assert "%20" not in settings.database.url
    assert "Engineering version" in settings.database.url


def test_database_url_can_be_overridden_completely():
    settings = _build(DATABASE__URL="postgresql+asyncpg://u:p@host/db")

    assert settings.database.url == "postgresql+asyncpg://u:p@host/db"


def test_key_file_defaults_under_keys_dir(tmp_path: Path):
    settings = _build(PATHS__DATA_ROOT=str(tmp_path))

    assert settings.security.key_file == tmp_path / "keys" / "master.key"


def test_prod_rejects_dev_secret_key():
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        _build(APP__ENV="prod")


def test_prod_accepts_explicit_secret_key():
    settings = _build(
        APP__ENV="prod",
        SECURITY__SECRET_KEY="s" * 32,
        SECURITY__COOKIE_SECURE="true",
    )

    assert settings.app.is_prod
    assert settings.security.secret_key.get_secret_value() == "s" * 32
    assert settings.security.cookie_secure is True


def test_unknown_channel_is_rejected():
    with pytest.raises(ValidationError, match="未知渠道"):
        _build(CHANNELS__ENABLED='["wechat_work"]')


def test_known_channels_are_accepted():
    settings = _build(CHANNELS__ENABLED='["feishu", "telegram"]')

    assert settings.channels.enabled == ["feishu", "telegram"]


def test_ensure_dirs_creates_all_runtime_dirs(tmp_path: Path):
    root = tmp_path / "data"
    settings = _build(PATHS__DATA_ROOT=str(root))

    settings.paths.ensure_dirs()

    for name in ("db", "workspaces", "sessions", "ipc", "keys", "logs"):
        assert (root / name).is_dir(), f"{name} 未创建"


def test_ensure_dirs_is_idempotent(tmp_path: Path):
    settings = _build(PATHS__DATA_ROOT=str(tmp_path))

    settings.paths.ensure_dirs()
    settings.paths.ensure_dirs()

    assert settings.paths.db_dir.is_dir()


def test_safe_dict_masks_secret_key():
    settings = _build(SECURITY__SECRET_KEY="super-secret-value")

    dumped = settings.safe_dict()
    assert dumped["security"]["secret_key"] == "***"
    assert "super-secret-value" not in str(dumped)


def test_get_settings_returns_singleton():
    assert get_settings() is get_settings()


def test_reload_settings_picks_up_new_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HAPPYCLAW_APP__PORT", "9100")
    assert get_settings().app.port == 9100

    monkeypatch.setenv("HAPPYCLAW_APP__PORT", "9200")
    assert get_settings().app.port == 9100, "未重载时应保持旧值"

    reload_settings()
    assert get_settings().app.port == 9200
