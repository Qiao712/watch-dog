# -*- coding: utf-8 -*-
"""服务端配置模块。

所有配置都通过 ``WD_`` 前缀的环境变量读取，便于在 systemd 中通过
``EnvironmentFile`` 注入；本地开发时也可以写入项目根目录或 ``server/``
目录下的 ``.env`` 文件（不会覆盖已存在的环境变量）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SERVER_DIR.parent


def _load_dotenv() -> None:
    """加载 .env 文件，已存在的环境变量优先。"""
    for path in (PROJECT_DIR / ".env", SERVER_DIR / ".env"):
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            # 去掉成对的引号，保留值中的其他字符（例如密码里的 #）
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key:
                os.environ.setdefault(key, value)


def _env(name: str, default: str = "") -> str:
    """读取字符串环境变量。"""
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    """读取整数环境变量，非法值直接报错，避免带病启动。"""
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是整数，当前值：{raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    """读取浮点数环境变量。"""
    raw = _env(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是数字，当前值：{raw!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔环境变量，支持 1/0、true/false、yes/no、on/off。"""
    raw = _env(name)
    if not raw:
        return default
    lowered = raw.lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"环境变量 {name} 必须是布尔值，当前值：{raw!r}")


def _resolve_path(name: str, default: str) -> Path:
    """解析路径；相对路径以 server/ 目录为基准。"""
    value = _env(name) or default
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = SERVER_DIR / path
    return path.resolve()


@dataclass(frozen=True)
class Settings:
    """不可变的运行配置。"""

    host: str
    port: int
    db_path: Path
    heartbeat_interval: int
    offline_after_misses: int
    check_interval: float
    email_enabled: bool
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    alert_from: str
    alert_to: str
    alert_repeat_minutes: int
    alert_retry_seconds: int
    token: str
    timezone: str
    site_name: str
    public_url: str

    @property
    def offline_threshold_seconds(self) -> int:
        """连续丢失多少次心跳后判定离线（秒）。"""
        return self.heartbeat_interval * self.offline_after_misses

    @property
    def email_configured(self) -> bool:
        """SMTP 与收件人是否配置完整。"""
        return all(
            (
                self.smtp_host,
                self.smtp_user,
                self.smtp_password,
                self.alert_from,
                self.alert_to,
            )
        )

    @classmethod
    def from_env(cls) -> "Settings":
        """从环境变量构造配置。"""
        _load_dotenv()

        heartbeat_interval = _env_int("WD_HEARTBEAT_INTERVAL", 10)
        offline_after_misses = _env_int("WD_OFFLINE_AFTER_MISSES", 3)
        smtp_user = _env("WD_SMTP_USER")

        if heartbeat_interval < 1:
            raise ValueError("WD_HEARTBEAT_INTERVAL 必须大于等于 1 秒")
        if offline_after_misses < 1:
            raise ValueError("WD_OFFLINE_AFTER_MISSES 必须大于等于 1")

        return cls(
            host=_env("WD_HOST", "0.0.0.0"),
            port=_env_int("WD_PORT", 8000),
            db_path=_resolve_path("WD_DB_PATH", "data/watchdog.db"),
            heartbeat_interval=heartbeat_interval,
            offline_after_misses=offline_after_misses,
            check_interval=_env_float("WD_CHECK_INTERVAL", 2.0),
            email_enabled=_env_bool("WD_EMAIL_ENABLED", True),
            smtp_host=_env("WD_SMTP_HOST", "smtp.163.com"),
            smtp_port=_env_int("WD_SMTP_PORT", 465),
            smtp_user=smtp_user,
            smtp_password=_env("WD_SMTP_PASSWORD"),
            alert_from=_env("WD_ALERT_FROM") or smtp_user,
            alert_to=_env("WD_ALERT_TO"),
            alert_repeat_minutes=_env_int("WD_ALERT_REPEAT_MINUTES", 30),
            alert_retry_seconds=_env_int("WD_ALERT_RETRY_SECONDS", 60),
            token=_env("WD_TOKEN"),
            timezone=_env("WD_TIMEZONE", "Asia/Shanghai"),
            site_name=_env("WD_SITE_NAME", "WatchDog"),
            public_url=_env("WD_PUBLIC_URL").rstrip("/"),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程内缓存配置，保证各模块看到同一份设置。"""
    return Settings.from_env()
