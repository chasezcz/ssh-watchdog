from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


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
    def from_env(cls) -> Config:
        token = os.environ.get("TELEGRAM_BOT_API", "")
        chat_ids_str = os.environ.get("TELEGRAM_ALLOWED_CHAT_IDS", "")
        if not token:
            raise ValueError("TELEGRAM_BOT_API 环境变量未设置")
        chat_ids = []
        if chat_ids_str:
            chat_ids = [int(x.strip()) for x in chat_ids_str.split(",") if x.strip()]
        return cls(bot_token=token, allowed_chat_ids=chat_ids)
