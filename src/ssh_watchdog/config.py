from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path = Path(".env")) -> dict[str, str]:
    """解析 .env 文件为 dict，不覆盖已有环境变量。"""
    if not path.exists():
        return {}
    result = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            result[key] = value
    return result


@dataclass
class Config:
    bot_token: str
    allowed_chat_ids: list[int] = field(default_factory=list)
    socket_path: str = "/var/run/ssh-watchdog.sock"
    db_path: str = "/var/lib/ssh-watchdog/state.db"
    log_path: str = "/var/log/ssh-watchdog/daemon.log"

    @classmethod
    def from_file(cls, path: Path) -> Config:
        if not path.exists():
            raise FileNotFoundError(f"配置文件不存在: {path}")
        data = tomllib.loads(path.read_text())
        tg = data.get("telegram", {})
        daemon = data.get("daemon", {})
        return cls(
            bot_token=tg.get("bot_token", ""),
            allowed_chat_ids=tg.get("allowed_chat_ids", []),
            socket_path=daemon.get("socket_path", cls.socket_path),
            db_path=daemon.get("db_path", cls.db_path),
            log_path=daemon.get("log_path", cls.log_path),
        )

    @classmethod
    def from_env(cls, dotenv_path: Path | str = Path(".env")) -> Config:
        """从环境变量读取配置，环境变量缺失时自动尝试读取 .env 文件。"""
        dotenv = _load_dotenv(Path(dotenv_path))

        def _get(key: str) -> str:
            return os.environ.get(key, "") or dotenv.get(key, "")

        token = _get("TELEGRAM_BOT_API")
        chat_ids_str = _get("TELEGRAM_ALLOWED_CHAT_IDS")
        if not token:
            raise ValueError("TELEGRAM_BOT_API 未设置（检查环境变量或 .env 文件）")
        chat_ids = []
        if chat_ids_str:
            chat_ids = [int(x.strip()) for x in chat_ids_str.split(",") if x.strip()]
        return cls(bot_token=token, allowed_chat_ids=chat_ids)
