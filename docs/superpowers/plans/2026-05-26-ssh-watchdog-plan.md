# SSH Watchdog 实施计划

> **给执行 agent 的说明：** 请使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 来逐任务执行本计划。每个步骤用 checkbox（`- [ ]`）追踪进度。

**目标：** 构建一个 macOS LaunchDaemon 服务，监控本机 SSH 登录并通过 Telegram bot（中文通知）实时推送会话与命令，支持反向踢人、封 IP、关 sshd，同时提供本机 CLI 控制工具。

**架构：** 单一 Python asyncio 守护进程，通过 Unix domain socket 接收来自 sshrc/shell hook 的事件帧和来自 CLI 的管理帧，内部按 `kind` 字段路由到不同 handler。Telegram 走长轮询。状态落 SQLite。封 IP 走 macOS pf 防火墙。Python 3.12+，uv 管理依赖。

**技术栈：** Python 3.12+, uv, aiosqlite, python-telegram-bot ≥21, asyncio, pytest + pytest-asyncio

**文件清单（计划覆盖的所有文件）：**

| 文件 | 职责 |
|---|---|
| `pyproject.toml` | 项目元数据、依赖、脚本入口 |
| `src/ssh_watchdog/__init__.py` | 空 |
| `src/ssh_watchdog/__main__.py` | `python -m ssh_watchdog` 入口 |
| `src/ssh_watchdog/config.py` | TOML 配置读取 + 环境变量 fallback |
| `src/ssh_watchdog/db.py` | SQLite schema、SessionRepo、CommandRepo、BanRepo、MetaRepo |
| `src/ssh_watchdog/ipc.py` | NDJSON 帧编解码（encode_frame / decode_frame） |
| `src/ssh_watchdog/socket_server.py` | Unix socket 服务端（asyncio），逐行读帧，调 handler |
| `src/ssh_watchdog/router.py` | EventRouter：按 frame.kind 分发到各 handler |
| `src/ssh_watchdog/daemon.py` | 守护进程主入口，组装所有组件，信号处理 |
| `src/ssh_watchdog/hooks.py` | `hook sshrc` / `hook cmd` 子命令（fire-and-forget 写 socket） |
| `src/ssh_watchdog/actions.py` | ActionExecutor：ban/unban/kill/stop_ssh/start_ssh |
| `src/ssh_watchdog/log_stream.py` | `log stream` 订阅 + 解析 |
| `src/ssh_watchdog/nettop.py` | nettop 采样器 |
| `src/ssh_watchdog/telegram_bot.py` | Telegram bot（中文通知、InlineKeyboard、合批） |
| `src/ssh_watchdog/cli.py` | argparse 主入口，所有子命令 |
| `src/ssh_watchdog/installer.py` | setup / uninstall（marker 方式修改系统文件） |
| `system/sshrc.sh` | /etc/ssh/sshrc 模板 |
| `system/zshrc.snippet.sh` | /etc/zshrc 追加内容 |
| `system/bashrc.snippet.sh` | /etc/bashrc 追加内容 |
| `system/dev.chase.ssh-watchdog.plist` | LaunchDaemon plist |
| `system/ssh-watchdog.pf.anchor` | pf anchor 规则 |
| `tests/test_config.py` | 配置读取测试 |
| `tests/test_db.py` | 数据层测试 |
| `tests/test_ipc.py` | 帧编解码测试 |
| `tests/test_actions.py` | 动作执行测试（fake subprocess） |
| `tests/test_log_stream_parser.py` | 日志解析测试 |
| `tests/test_telegram_bot.py` | Telegram 回调测试 |
| `tests/fixtures/sshd_log_samples.ndjson` | 真实 log stream 样本 |
| `tests/integration/test_end_to_end.py` | 端到端集成测试 |

---

### 任务 1：项目脚手架

**创建文件：** `pyproject.toml`、`src/ssh_watchdog/__init__.py`、`src/ssh_watchdog/__main__.py`

- [ ] **步骤 1：写 pyproject.toml**

```toml
[project]
name = "ssh-watchdog"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
    "python-telegram-bot>=21",
]

[project.scripts]
ssh-watchdog = "ssh_watchdog.cli:main"

[dependency-groups]
dev = [
    "pytest>=8",
    "pytest-asyncio",
    "ruff",
    "mypy",
]
```

- [ ] **步骤 2：跑 uv sync 生成锁文件和 venv**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv sync
```
预期：生成 `uv.lock` 和 `.venv/`。

- [ ] **步骤 3：写空的 `__init__.py` 和 `__main__.py`**

`src/ssh_watchdog/__init__.py`：空文件。

`src/ssh_watchdog/__main__.py`：
```python
"""允许通过 python -m ssh_watchdog 启动 CLI。"""
from ssh_watchdog.cli import main

main()
```

- [ ] **步骤 4：验证 uv run 能启动（虽然后面才实现）**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run ssh-watchdog --help 2>&1 || true
```
预期：ImportError（cli 还没写），但证明 venv 和包结构正确即可。创建完目录后先跳过。

- [ ] **步骤 5：提交**

```bash
git add pyproject.toml uv.lock src/ .gitignore
git commit -m "feat: 初始化项目脚手架，uv + Python 3.12+"
```

---

### 任务 2：配置读取

**创建文件：** `src/ssh_watchdog/config.py`、`tests/test_config.py`

- [ ] **步骤 1：写配置模块的测试**

```python
# tests/test_config.py
import tempfile
import os
from pathlib import Path
from ssh_watchdog.config import Config


class TestConfigFromFile:
    def test_reads_bot_token_and_chat_ids(self):
        toml_content = """\
[telegram]
bot_token = "12345:abc"
allowed_chat_ids = [111, 222]

[daemon]
socket_path = "/tmp/test.sock"
db_path = "/tmp/test.db"
log_path = "/tmp/test.log"
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".toml", delete=False) as f:
            f.write(toml_content)
            path = f.name
        try:
            cfg = Config.from_file(Path(path))
            assert cfg.bot_token == "12345:abc"
            assert cfg.allowed_chat_ids == [111, 222]
            assert cfg.socket_path == "/tmp/test.sock"
            assert cfg.db_path == "/tmp/test.db"
            assert cfg.log_path == "/tmp/test.log"
        finally:
            os.unlink(path)

    def test_missing_file_raises(self):
        import pytest
        with pytest.raises(FileNotFoundError):
            Config.from_file(Path("/nonexistent/config.toml"))


class TestConfigFromEnv:
    def test_reads_from_env_vars(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_API", "env_token")
        monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "111,222,333")

        cfg = Config.from_env()
        assert cfg.bot_token == "env_token"
        assert cfg.allowed_chat_ids == [111, 222, 333]
        # 使用默认路径
        assert cfg.socket_path == "/var/run/ssh-watchdog.sock"
        assert cfg.db_path == "/var/lib/ssh-watchdog/state.db"

    def test_missing_bot_token_raises(self, monkeypatch):
        import pytest
        monkeypatch.delenv("TELEGRAM_BOT_API", raising=False)
        monkeypatch.delenv("TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
        with pytest.raises(ValueError, match="TELEGRAM_BOT_API"):
            Config.from_env()
```

- [ ] **步骤 2：跑测试确认失败**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_config.py -v
```
预期：ModuleNotFoundError（config 模块还不存在）

- [ ] **步骤 3：实现 Config**

```python
# src/ssh_watchdog/config.py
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
```

- [ ] **步骤 4：跑测试确认通过**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_config.py -v
```
预期：2 passed

- [ ] **步骤 5：提交**

```bash
git add src/ssh_watchdog/config.py tests/test_config.py
git commit -m "feat: 添加 TOML 配置读取，支持环境变量 fallback"
```

---

### 任务 3：数据库层（SQLite schema + repo）

**创建文件：** `src/ssh_watchdog/db.py`、`tests/test_db.py`

- [ ] **步骤 1：写数据库层测试**

```python
# tests/test_db.py
import pytest
from ssh_watchdog.db import (
    init_db,
    SessionRepo,
    CommandRepo,
    BanRepo,
    MetaRepo,
)


@pytest.fixture
async def db():
    conn = await init_db(":memory:")
    yield conn
    await conn.close()


@pytest.mark.asyncio
class TestSessionRepo:
    async def test_open_and_get_active(self, db):
        repo = SessionRepo(db)
        sid = await repo.open_session(
            user="chase",
            src_ip="1.2.3.4",
            src_port=54231,
            dst_ip="192.168.1.10",
            dst_port=22,
            sshd_pid=12345,
            tty="ttys003",
        )
        assert sid == 1

        active = await repo.get_active_sessions()
        assert len(active) == 1
        assert active[0]["user"] == "chase"
        assert active[0]["src_ip"] == "1.2.3.4"

    async def test_close_session(self, db):
        repo = SessionRepo(db)
        sid = await repo.open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=12345, tty="ttys003",
        )
        await repo.close_session(sid, reason="logout")
        active = await repo.get_active_sessions()
        assert len(active) == 0

        row = await repo.get_session(sid)
        assert row["closed_at"] is not None
        assert row["close_reason"] == "logout"

    async def test_find_by_ssh_conn(self, db):
        repo = SessionRepo(db)
        await repo.open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=12345, tty="ttys003",
        )
        found = await repo.find_by_ssh_conn("1.2.3.4", 54231)
        assert found is not None
        assert found["user"] == "chase"

        not_found = await repo.find_by_ssh_conn("9.9.9.9", 99999)
        assert not_found is None

    async def test_get_history(self, db):
        repo = SessionRepo(db)
        await repo.open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=12345, tty="ttys003",
        )
        await repo.close_session(1, reason="logout")

        history = await repo.get_history(since_seconds=86400)
        assert len(history) == 1

    async def test_update_bytes(self, db):
        repo = SessionRepo(db)
        await repo.open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=12345, tty="ttys003",
        )
        await repo.update_bytes(1, bytes_in=1024, bytes_out=2048, source="nettop")
        row = await repo.get_session(1)
        assert row["bytes_in"] == 1024
        assert row["bytes_out"] == 2048
        assert row["bytes_source"] == "nettop"

    async def test_close_orphaned_sessions(self, db):
        repo = SessionRepo(db)
        await repo.open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=99999, tty="ttys003",
        )
        # 99999 这个 PID 不存在，标记为 orphaned
        count = await repo.close_orphaned_sessions()
        assert count == 1
        row = await repo.get_session(1)
        assert row["close_reason"] == "orphaned"


@pytest.mark.asyncio
class TestCommandRepo:
    async def test_record_and_get_commands(self, db):
        srepo = SessionRepo(db)
        crepo = CommandRepo(db)
        sid = await srepo.open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=12345, tty="ttys003",
        )
        await crepo.record_command(session_id=sid, shell_pid=12350, cmd="ls -la")
        await crepo.record_command(session_id=sid, shell_pid=12350, cmd="vim test.py")

        cmds = await crepo.get_commands(sid)
        assert len(cmds) == 2
        assert cmds[0]["cmd"] == "ls -la"
        assert cmds[1]["cmd"] == "vim test.py"

    async def test_cascade_delete(self, db):
        srepo = SessionRepo(db)
        crepo = CommandRepo(db)
        sid = await srepo.open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=12345, tty="ttys003",
        )
        await crepo.record_command(session_id=sid, shell_pid=12350, cmd="test")
        await db.execute("DELETE FROM sessions WHERE id = ?", (sid,))
        await db.commit()
        cmds = await crepo.get_commands(sid)
        assert len(cmds) == 0


@pytest.mark.asyncio
class TestBanRepo:
    async def test_add_remove_list(self, db):
        repo = BanRepo(db)
        await repo.add_ban("1.2.3.4", reason="test", banned_by="cli")
        assert await repo.ban_exists("1.2.3.4") is True
        assert await repo.ban_exists("5.6.7.8") is False

        bans = await repo.get_all_bans()
        assert len(bans) == 1
        assert bans[0]["ip"] == "1.2.3.4"

        await repo.remove_ban("1.2.3.4")
        assert await repo.ban_exists("1.2.3.4") is False


@pytest.mark.asyncio
class TestMetaRepo:
    async def test_set_get(self, db):
        repo = MetaRepo(db)
        await repo.set("schema_version", "1")
        assert await repo.get("schema_version") == "1"
        assert await repo.get("nonexistent") is None
```

- [ ] **步骤 2：跑测试确认失败**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_db.py -v
```
预期：ModuleNotFoundError

- [ ] **步骤 3：实现数据库层**

```python
# src/ssh_watchdog/db.py
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  user          TEXT NOT NULL,
  src_ip        TEXT NOT NULL,
  src_port      INTEGER NOT NULL,
  dst_ip        TEXT NOT NULL,
  dst_port      INTEGER NOT NULL,
  sshd_pid      INTEGER NOT NULL,
  tty           TEXT,
  opened_at     TEXT NOT NULL,
  closed_at     TEXT,
  close_reason  TEXT,
  bytes_in      INTEGER NOT NULL DEFAULT 0,
  bytes_out     INTEGER NOT NULL DEFAULT 0,
  bytes_source  TEXT,
  muted         INTEGER NOT NULL DEFAULT 0,
  tg_message_id INTEGER,
  tg_chat_id    INTEGER
);

CREATE INDEX IF NOT EXISTS idx_sessions_open
  ON sessions(closed_at) WHERE closed_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_sessions_src
  ON sessions(src_ip, opened_at);

CREATE TABLE IF NOT EXISTS commands (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  ran_at      TEXT NOT NULL,
  shell_pid   INTEGER NOT NULL,
  cmd         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_commands_session
  ON commands(session_id, ran_at);

CREATE TABLE IF NOT EXISTS bans (
  ip          TEXT PRIMARY KEY,
  reason      TEXT,
  banned_at   TEXT NOT NULL,
  banned_by   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def init_db(db_path: str) -> aiosqlite.Connection:
    parent = Path(db_path).parent
    if str(parent) != ":memory":
        parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(db_path)
    await conn.executescript(SCHEMA)
    await conn.commit()
    conn.row_factory = aiosqlite.Row
    return conn


class SessionRepo:
    def __init__(self, db: aiosqlite.Connection):
        self.db = db

    async def open_session(self, *, user: str, src_ip: str, src_port: int,
                           dst_ip: str, dst_port: int, sshd_pid: int,
                           tty: str | None = None) -> int:
        cursor = await self.db.execute(
            """INSERT INTO sessions (user, src_ip, src_port, dst_ip, dst_port,
               sshd_pid, tty, opened_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (user, src_ip, src_port, dst_ip, dst_port, sshd_pid, tty, _now()),
        )
        await self.db.commit()
        return cursor.lastrowid

    async def close_session(self, session_id: int, *, reason: str) -> None:
        await self.db.execute(
            "UPDATE sessions SET closed_at = ?, close_reason = ? WHERE id = ?",
            (_now(), reason, session_id),
        )
        await self.db.commit()

    async def get_session(self, session_id: int) -> dict | None:
        cursor = await self.db.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def get_active_sessions(self) -> list[dict]:
        cursor = await self.db.execute(
            "SELECT * FROM sessions WHERE closed_at IS NULL ORDER BY opened_at DESC"
        )
        return [dict(r) for r in await cursor.fetchall()]

    async def find_by_ssh_conn(self, src_ip: str, src_port: int) -> dict | None:
        cursor = await self.db.execute(
            """SELECT * FROM sessions
               WHERE src_ip = ? AND src_port = ? AND closed_at IS NULL
               ORDER BY opened_at DESC LIMIT 1""",
            (src_ip, src_port),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def get_history(self, *, since_seconds: int) -> list[dict]:
        since = datetime.now(timezone.utc).isoformat()
        cursor = await self.db.execute(
            """SELECT s.*, COUNT(c.id) AS cmd_count
               FROM sessions s
               LEFT JOIN commands c ON c.session_id = s.id
               WHERE s.opened_at >= datetime(?, ?)
               GROUP BY s.id
               ORDER BY s.opened_at DESC""",
            (since, f"-{int(since_seconds)} seconds"),
        )
        return [dict(r) for r in await cursor.fetchall()]

    async def get_session_with_commands(self, session_id: int) -> dict | None:
        session = await self.get_session(session_id)
        if session is None:
            return None
        cursor = await self.db.execute(
            "SELECT * FROM commands WHERE session_id = ? ORDER BY ran_at",
            (session_id,),
        )
        session["commands"] = [dict(r) for r in await cursor.fetchall()]
        return session

    async def update_bytes(self, session_id: int, *, bytes_in: int,
                           bytes_out: int, source: str) -> None:
        await self.db.execute(
            """UPDATE sessions SET bytes_in = ?, bytes_out = ?, bytes_source = ?
               WHERE id = ?""",
            (bytes_in, bytes_out, source, session_id),
        )
        await self.db.commit()

    async def set_muted(self, session_id: int, muted: bool) -> None:
        await self.db.execute(
            "UPDATE sessions SET muted = ? WHERE id = ?",
            (1 if muted else 0, session_id),
        )
        await self.db.commit()

    async def set_tg_message_id(self, session_id: int, tg_chat_id: int,
                                tg_message_id: int) -> None:
        await self.db.execute(
            "UPDATE sessions SET tg_chat_id = ?, tg_message_id = ? WHERE id = ?",
            (tg_chat_id, tg_message_id, session_id),
        )
        await self.db.commit()

    async def close_orphaned_sessions(self) -> int:
        """把所有 closed_at IS NULL 且 sshd_pid 已不存在的会话标记为 orphaned。
        返回被标记的数量。"""
        cursor = await self.db.execute(
            "SELECT id, sshd_pid FROM sessions WHERE closed_at IS NULL"
        )
        count = 0
        for row in await cursor.fetchall():
            pid = row["sshd_pid"]
            try:
                os.kill(pid, 0)
            except (OSError, ProcessLookupError):
                await self.close_session(row["id"], reason="orphaned")
                count += 1
        return count


class CommandRepo:
    def __init__(self, db: aiosqlite.Connection):
        self.db = db

    async def record_command(self, *, session_id: int, shell_pid: int,
                             cmd: str) -> int:
        cursor = await self.db.execute(
            "INSERT INTO commands (session_id, ran_at, shell_pid, cmd) VALUES (?, ?, ?, ?)",
            (session_id, _now(), shell_pid, cmd),
        )
        await self.db.commit()
        return cursor.lastrowid

    async def get_commands(self, session_id: int) -> list[dict]:
        cursor = await self.db.execute(
            "SELECT * FROM commands WHERE session_id = ? ORDER BY ran_at",
            (session_id,),
        )
        return [dict(r) for r in await cursor.fetchall()]


class BanRepo:
    def __init__(self, db: aiosqlite.Connection):
        self.db = db

    async def add_ban(self, ip: str, *, reason: str = "", banned_by: str = "cli") -> None:
        await self.db.execute(
            "INSERT OR REPLACE INTO bans (ip, reason, banned_at, banned_by) VALUES (?, ?, ?, ?)",
            (ip, reason, _now(), banned_by),
        )
        await self.db.commit()

    async def remove_ban(self, ip: str) -> None:
        await self.db.execute("DELETE FROM bans WHERE ip = ?", (ip,))
        await self.db.commit()

    async def ban_exists(self, ip: str) -> bool:
        cursor = await self.db.execute("SELECT 1 FROM bans WHERE ip = ?", (ip,))
        return await cursor.fetchone() is not None

    async def get_all_bans(self) -> list[dict]:
        cursor = await self.db.execute("SELECT * FROM bans ORDER BY banned_at DESC")
        return [dict(r) for r in await cursor.fetchall()]


class MetaRepo:
    def __init__(self, db: aiosqlite.Connection):
        self.db = db

    async def get(self, key: str) -> str | None:
        cursor = await self.db.execute("SELECT value FROM meta WHERE key = ?", (key,))
        row = await cursor.fetchone()
        return row["value"] if row else None

    async def set(self, key: str, value: str) -> None:
        await self.db.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value)
        )
        await self.db.commit()
```

注意：`aiosqlite` 还不是依赖，需要在 pyproject.toml 里加上：

修改 `pyproject.toml`，把 dependencies 改为：
```toml
dependencies = [
    "python-telegram-bot>=21",
    "aiosqlite>=0.20",
]
```

然后运行：
```bash
uv sync
```

- [ ] **步骤 4：跑测试确认通过**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_db.py -v
```
预期：全部通过

- [ ] **步骤 5：提交**

```bash
git add pyproject.toml uv.lock src/ssh_watchdog/db.py tests/test_db.py
git commit -m "feat: 添加 SQLite 数据层，含 sessions/commands/bans/meta 四表的 repo"
```

---

### 任务 4：IPC 帧编解码

**创建文件：** `src/ssh_watchdog/ipc.py`、`tests/test_ipc.py`

- [ ] **步骤 1：写 IPC 测试**

```python
# tests/test_ipc.py
import json
import pytest
from ssh_watchdog.ipc import encode_frame, decode_frame, DecodeError


class TestEncodeFrame:
    def test_basic_frame(self):
        result = encode_frame("session.open", user="chase", src_ip="1.2.3.4")
        assert result.endswith(b"\n")
        data = json.loads(result)
        assert data["kind"] == "session.open"
        assert data["user"] == "chase"

    def test_unicode_command(self):
        result = encode_frame("cmd", cmd="echo '你好世界'")
        assert b"\n" in result
        data = json.loads(result)
        assert data["cmd"] == "echo '你好世界'"

    def test_empty_fields(self):
        result = encode_frame("test")
        data = json.loads(result)
        assert data["kind"] == "test"


class TestDecodeFrame:
    def test_valid_frame(self):
        line = b'{"kind": "session.open", "user": "chase"}\n'
        result = decode_frame(line)
        assert result["kind"] == "session.open"
        assert result["user"] == "chase"

    def test_invalid_json_raises_decode_error(self):
        with pytest.raises(DecodeError):
            decode_frame(b"not json\n")

    def test_missing_kind_raises_decode_error(self):
        with pytest.raises(DecodeError, match="kind"):
            decode_frame(b'{"user": "chase"}\n')

    def test_empty_bytes_raises_decode_error(self):
        with pytest.raises(DecodeError):
            decode_frame(b"\n")

    def test_large_frame(self):
        large_cmd = "x" * 8000
        line = encode_frame("cmd", cmd=large_cmd)
        result = decode_frame(line)
        assert result["cmd"] == large_cmd


class TestRoundTrip:
    def test_session_open_round_trip(self):
        original = {
            "kind": "session.open",
            "ts": "2026-05-26T14:30:11+00:00",
            "user": "chase",
            "ssh_conn": "1.2.3.4 54231 192.168.1.10 22",
            "tty": "ttys003",
            "sshd_pid": 12345,
        }
        encoded = encode_frame(**original)
        decoded = decode_frame(encoded)
        for key in original:
            assert decoded[key] == original[key]

    def test_admin_frame_round_trip(self):
        original = {
            "kind": "admin.ban",
            "ip": "1.2.3.4",
            "reason": "manual",
            "by": "cli",
        }
        encoded = encode_frame(**original)
        decoded = decode_frame(encoded)
        assert decoded == original
```

- [ ] **步骤 2：跑测试确认失败**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_ipc.py -v
```
预期：ModuleNotFoundError

- [ ] **步骤 3：实现 IPC 模块**

```python
# src/ssh_watchdog/ipc.py
from __future__ import annotations

import json
from typing import Any


class DecodeError(Exception):
    """帧解码失败。"""


MAX_FRAME_BYTES = 8192


def encode_frame(kind: str, **kwargs: Any) -> bytes:
    """将 kind + 关键字参数编码为一字节的 NDJSON 行（以 \n 结尾）。"""
    payload = {"kind": kind, **kwargs}
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def decode_frame(line: bytes) -> dict[str, Any]:
    """将一字节的 NDJSON 行解码为 dict。出错时抛出 DecodeError。"""
    stripped = line.strip()
    if not stripped:
        raise DecodeError("收到空帧")
    if len(stripped) > MAX_FRAME_BYTES:
        raise DecodeError(f"帧过大 ({len(stripped)} > {MAX_FRAME_BYTES})")
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise DecodeError(f"无效 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise DecodeError("帧必须是 JSON 对象")
    if "kind" not in data:
        raise DecodeError("帧缺少 'kind' 字段")
    return data
```

- [ ] **步骤 4：跑测试确认通过**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_ipc.py -v
```
预期：全部通过

- [ ] **步骤 5：提交**

```bash
git add src/ssh_watchdog/ipc.py tests/test_ipc.py
git commit -m "feat: 添加 NDJSON IPC 帧编解码模块"
```

---

### 任务 5：Unix socket 服务端 + 事件路由 + 守护进程主入口

**创建文件：** `src/ssh_watchdog/socket_server.py`、`src/ssh_watchdog/router.py`、`src/ssh_watchdog/daemon.py`

- [ ] **步骤 1：写 socket_server**

```python
# src/ssh_watchdog/socket_server.py
from __future__ import annotations

import asyncio
import logging
import os
from typing import Awaitable, Callable, Optional

from ssh_watchdog.ipc import DecodeError, decode_frame, encode_frame

logger = logging.getLogger(__name__)

Handler = Callable[[dict], Awaitable[Optional[dict]]]


async def create_unix_server(
    socket_path: str, handler: Handler, *, mode: int = 0o660
) -> asyncio.AbstractServer:
    if os.path.exists(socket_path):
        os.unlink(socket_path)

    server = await asyncio.start_unix_server(
        lambda r, w: _handle_client(r, w, handler),
        path=socket_path,
    )
    os.chmod(socket_path, mode)
    logger.info("Unix socket 监听在 %s (mode=%o)", socket_path, mode)
    return server


async def _handle_client(reader, writer, handler):
    try:
        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=300)
            if not line:
                break
            try:
                frame = decode_frame(line)
            except DecodeError as exc:
                logger.warning("帧解码失败: %s", exc)
                continue
            try:
                response = await handler(frame)
            except Exception:
                logger.exception("handler 内部异常")
                response = {"ok": False, "error": "内部错误"}

            if response is not None:
                writer.write(encode_frame(**response))
                await writer.drain()
    except asyncio.TimeoutError:
        pass
    except ConnectionResetError:
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def shutdown_server(server: asyncio.AbstractServer) -> None:
    server.close()
    try:
        await asyncio.wait_for(server.wait_closed(), timeout=5)
    except asyncio.TimeoutError:
        logger.warning("socket server 关闭超时")
```

- [ ] **步骤 2：写事件路由**

```python
# src/ssh_watchdog/router.py
from __future__ import annotations

import logging
from typing import Optional

import aiosqlite

from ssh_watchdog.db import SessionRepo, CommandRepo, BanRepo, MetaRepo

logger = logging.getLogger(__name__)


class EventRouter:
    def __init__(self, db: aiosqlite.Connection, actions, telegram=None):
        self.db = db
        self.sessions = SessionRepo(db)
        self.commands = CommandRepo(db)
        self.bans = BanRepo(db)
        self.meta = MetaRepo(db)
        self.actions = actions
        self.telegram = telegram

    async def handle(self, frame: dict) -> dict | None:
        kind = frame.get("kind", "")
        try:
            if kind == "session.open":
                return await self._session_open(frame)
            elif kind == "session.close":
                return await self._session_close(frame)
            elif kind == "cmd":
                return await self._cmd(frame)
            elif kind.startswith("admin."):
                return await self._admin(frame)
            else:
                logger.warning("未知 frame kind: %s", kind)
                return None
        except Exception:
            logger.exception("处理 frame 时出错: %s", kind)
            return {"ok": False, "error": "内部错误"}

    # ── hook 帧（fire-and-forget，返回 None）──

    async def _session_open(self, frame: dict) -> None:
        ssh_conn = frame.get("ssh_conn", "")
        parts = ssh_conn.split()
        if len(parts) != 4:
            return
        src_ip, src_port_str, dst_ip, dst_port_str = parts
        src_port = int(src_port_str)
        dst_port = int(dst_port_str)

        session_id = await self.sessions.open_session(
            user=frame.get("user", "unknown"),
            src_ip=src_ip,
            src_port=src_port,
            dst_ip=dst_ip,
            dst_port=dst_port,
            sshd_pid=frame.get("sshd_pid", 0),
            tty=frame.get("tty"),
        )

        if self.telegram:
            await self.telegram.notify_session_open(
                session_id=session_id,
                user=frame.get("user", "unknown"),
                src_ip=src_ip,
                src_port=src_port,
                tty=frame.get("tty", ""),
                opened_at=frame.get("ts", ""),
            )

    async def _session_close(self, frame: dict) -> None:
        ssh_conn = frame.get("ssh_conn", "")
        parts = ssh_conn.split()
        if len(parts) != 4:
            return
        src_ip, src_port_str, _, _ = parts
        src_port = int(src_port_str)

        session = await self.sessions.find_by_ssh_conn(src_ip, src_port)
        if session is None:
            return
        await self.sessions.close_session(session["id"], reason="logout")

        if self.telegram:
            await self.telegram.notify_session_close(
                session_id=session["id"],
                close_reason="logout",
            )

    async def _cmd(self, frame: dict) -> None:
        ssh_conn = frame.get("ssh_conn", "")
        parts = ssh_conn.split()
        if len(parts) != 4:
            return
        src_ip, src_port_str, _, _ = parts
        src_port = int(src_port_str)

        session = await self.sessions.find_by_ssh_conn(src_ip, src_port)
        if session is None:
            return
        await self.commands.record_command(
            session_id=session["id"],
            shell_pid=frame.get("shell_pid", 0),
            cmd=frame.get("cmd", ""),
        )

        if self.telegram and not session.get("muted"):
            await self.telegram.notify_command(
                session_id=session["id"],
                cmd=frame.get("cmd", ""),
                ran_at=frame.get("ts", ""),
            )

    # ── admin 帧（返回响应）──

    async def _admin(self, frame: dict) -> dict | None:
        kind = frame["kind"]
        if kind == "admin.ban":
            result = await self.actions.ban_ip(
                frame["ip"], reason=frame.get("reason", ""), by=frame.get("by", "cli")
            )
            return {"ok": result.ok, "data": result.message}

        elif kind == "admin.unban":
            result = await self.actions.unban_ip(frame["ip"])
            return {"ok": result.ok, "data": result.message}

        elif kind == "admin.bans":
            bans = await self.bans.get_all_bans()
            return {"ok": True, "data": bans}

        elif kind == "admin.sessions":
            sessions = await self.sessions.get_active_sessions()
            return {"ok": True, "data": sessions}

        elif kind == "admin.history":
            secs = frame.get("since_seconds", 86400)
            sessions = await self.sessions.get_history(since_seconds=secs)
            return {"ok": True, "data": sessions}

        elif kind == "admin.show":
            session = await self.sessions.get_session_with_commands(frame["session_id"])
            if session is None:
                return {"ok": False, "error": "会话不存在"}
            return {"ok": True, "data": session}

        elif kind == "admin.mute":
            await self.sessions.set_muted(frame["session_id"], True)
            return {"ok": True, "data": "已静默"}

        elif kind == "admin.unmute":
            await self.sessions.set_muted(frame["session_id"], False)
            return {"ok": True, "data": "已取消静默"}

        elif kind == "admin.kill":
            result = await self.actions.kill_session(frame["session_id"])
            return {"ok": result.ok, "data": result.message}

        elif kind == "admin.stop_ssh":
            result = await self.actions.stop_ssh()
            return {"ok": result.ok, "data": result.message}

        elif kind == "admin.start_ssh":
            result = await self.actions.start_ssh()
            return {"ok": result.ok, "data": result.message}

        elif kind == "admin.status":
            active_count = len(await self.sessions.get_active_sessions())
            ban_count = len(await self.bans.get_all_bans())
            return {
                "ok": True,
                "data": {
                    "active_sessions": active_count,
                    "total_bans": ban_count,
                },
            }

        return {"ok": False, "error": f"未知 admin 命令: {kind}"}
```

- [ ] **步骤 3：写守护进程主入口**

```python
# src/ssh_watchdog/daemon.py
from __future__ import annotations

import asyncio
import logging
import signal

from ssh_watchdog.config import Config
from ssh_watchdog.db import init_db
from ssh_watchdog.socket_server import create_unix_server, shutdown_server
from ssh_watchdog.router import EventRouter

logger = logging.getLogger(__name__)


async def run_daemon(config: Config) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    # 数据库
    db = await init_db(config.db_path)

    # 动作执行器（占位，等 actions.py 实现后替换）
    from ssh_watchdog.actions import ActionExecutor
    actions = ActionExecutor(db)

    # Telegram bot（占位，等 telegram_bot.py 实现后替换）
    telegram = None

    # 路由
    router = EventRouter(db, actions, telegram)

    # 启动时恢复 pf 封禁 + 清理死会话
    await actions.restore_bans_from_db()
    from ssh_watchdog.db import SessionRepo
    orphan_count = await SessionRepo(db).close_orphaned_sessions()
    if orphan_count:
        logger.info("清理了 %d 个孤儿会话", orphan_count)

    # Socket 服务端
    server = await create_unix_server(config.socket_path, router.handle)

    # 优雅退出
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _on_signal():
        logger.info("收到终止信号，正在关闭...")
        stop_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _on_signal)

    await stop_event.wait()

    # 关闭
    await shutdown_server(server)
    await db.close()
    logger.info("守护进程已退出")


def main() -> None:
    import sys
    config_path = "/etc/ssh-watchdog/config.toml"
    try:
        config = Config.from_file(config_path)
    except FileNotFoundError:
        config = Config.from_env()
    asyncio.run(run_daemon(config))
```

- [ ] **步骤 4：提交**

```bash
git add src/ssh_watchdog/socket_server.py src/ssh_watchdog/router.py src/ssh_watchdog/daemon.py
git commit -m "feat: 添加 Unix socket 服务端、事件路由、守护进程主入口"
```

---

### 任务 6：Hook 子命令（fire-and-forget）

**创建文件：** `src/ssh_watchdog/hooks.py`

- [ ] **步骤 1：实现 hooks 模块**

```python
# src/ssh_watchdog/hooks.py
from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime, timezone


SOCKET_PATH = "/var/run/ssh-watchdog.sock"
SEND_TIMEOUT = 2.0  # 秒


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _send_frame(kind: str, **kwargs) -> None:
    """向守护进程发送一帧。所有错误静默吞掉，绝不抛异常。"""
    payload = {"kind": kind, "ts": _now(), **kwargs}
    line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(SEND_TIMEOUT)
        sock.connect(SOCKET_PATH)
        sock.sendall(line)
        sock.close()
    except Exception:
        pass  # 守护进程没跑时不影响 shell 使用


def hook_sshrc(ppid: int, user: str, connection: str, tty: str) -> None:
    """sshrc 钩子：发 session.open，然后等待父 sshd 退出时发 session.close。"""
    _send_frame(
        "session.open",
        user=user,
        ssh_conn=connection,
        tty=tty,
        sshd_pid=ppid,
    )
    # 后台等待父 sshd 退出
    while True:
        time.sleep(2)
        try:
            os.kill(ppid, 0)
        except OSError:
            _send_frame(
                "session.close",
                ssh_conn=connection,
                sshd_pid=ppid,
            )
            break


def hook_cmd(connection: str, pid: int, cmd: str) -> None:
    """preexec / DEBUG trap 钩子：发送一条命令。必须尽快返回。"""
    _send_frame(
        "cmd",
        ssh_conn=connection,
        shell_pid=pid,
        cmd=cmd,
    )
```

- [ ] **步骤 2：提交**

```bash
git add src/ssh_watchdog/hooks.py
git commit -m "feat: 添加 sshrc 和 shell 命令钩子（fire-and-forget）"
```

---

### 任务 7：动作执行器（pfctl / launchctl / kill）

**创建文件：** `src/ssh_watchdog/actions.py`、`tests/test_actions.py`

- [ ] **步骤 1：写 actions 测试**

```python
# tests/test_actions.py
import subprocess
import pytest
from ssh_watchdog.actions import ActionExecutor


@pytest.fixture
async def executor():
    import aiosqlite
    from ssh_watchdog.db import init_db
    db = await init_db(":memory:")
    ex = ActionExecutor(db)
    yield ex
    await db.close()


class TestBanIp:
    @pytest.mark.asyncio
    async def test_valid_ip_calls_pfctl(self, executor, monkeypatch):
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)
        monkeypatch.setattr("os.kill", lambda pid, sig: None)

        result = await executor.ban_ip("1.2.3.4", reason="test", by="cli")
        assert result.ok is True
        assert any("1.2.3.4" in str(a) for a in calls)

    @pytest.mark.asyncio
    async def test_invalid_ip_rejected(self, executor, monkeypatch):
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)
        result = await executor.ban_ip("1.2.3.4; rm -rf /", reason="test", by="cli")
        assert result.ok is False
        assert len(calls) == 0  # 没调用外部命令

    @pytest.mark.asyncio
    async def test_shell_injection_blocked(self, executor, monkeypatch):
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)
        result = await executor.ban_ip("$(whoami)", reason="x", by="cli")
        assert result.ok is False
        assert len(calls) == 0


class TestKillSession:
    @pytest.mark.asyncio
    async def test_kill_active_session(self, executor, monkeypatch):
        from ssh_watchdog.db import SessionRepo
        sid = await SessionRepo(executor.db).open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=12345, tty="ttys003",
        )

        kill_calls = []

        def fake_kill(pid, sig):
            kill_calls.append((pid, sig))

        monkeypatch.setattr("os.kill", fake_kill)
        import signal
        result = await executor.kill_session(sid)
        assert result.ok is True
        assert kill_calls[0] == (12345, signal.SIGHUP)


class TestStopSsh:
    @pytest.mark.asyncio
    async def test_calls_systemsetup(self, executor, monkeypatch):
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)
        monkeypatch.setattr("os.kill", lambda pid, sig: None)

        result = await executor.stop_ssh()
        assert result.ok is True
        assert any("systemsetup" in str(a) for a in calls)

    @pytest.mark.asyncio
    async def test_fallback_to_launchctl(self, executor, monkeypatch):
        call_count = [0]

        def fake_run(args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                # 第一次 systemsetup 失败
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="error")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)
        monkeypatch.setattr("os.kill", lambda pid, sig: None)

        result = await executor.stop_ssh()
        assert result.ok is True
        assert call_count[0] >= 2  # 至少调了两次（systemsetup 失败 → launchctl）
```

- [ ] **步骤 2：跑测试确认失败**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_actions.py -v
```
预期：ModuleNotFoundError

- [ ] **步骤 3：实现 actions**

```python
# src/ssh_watchdog/actions.py
from __future__ import annotations

import ipaddress
import logging
import os
import signal
import subprocess
from dataclasses import dataclass, field
from typing import Any

import aiosqlite

from ssh_watchdog.db import SessionRepo, BanRepo

logger = logging.getLogger(__name__)


@dataclass
class ActionResult:
    ok: bool
    message: str
    data: Any = None


class ActionExecutor:
    def __init__(self, db: aiosqlite.Connection):
        self.db = db
        self.sessions = SessionRepo(db)
        self.bans = BanRepo(db)

    def _validate_ip(self, ip: str) -> str | None:
        """验证 IP 地址，无效返回错误消息，有效返回 None。"""
        try:
            ipaddress.ip_address(ip)
            return None
        except ValueError:
            return f"无效 IP 地址: {ip}"

    def _run(self, *args: str) -> tuple[int, str, str]:
        """运行外部命令，shell=False，返回 (returncode, stdout, stderr)。"""
        logger.debug("执行: %s", args)
        result = subprocess.run(
            list(args), capture_output=True, text=True, timeout=30
        )
        return result.returncode, result.stdout.strip(), result.stderr.strip()

    # ── ban / unban ──

    async def ban_ip(self, ip: str, *, reason: str = "", by: str = "cli") -> ActionResult:
        err = self._validate_ip(ip)
        if err:
            return ActionResult(ok=False, message=err)

        rc, out, err_out = self._run("pfctl", "-a", "ssh-watchdog", "-t", "ssh_bans", "-T", "add", ip)
        if rc != 0:
            return ActionResult(ok=False, message=f"pfctl 失败: {err_out or out}")

        await self.bans.add_ban(ip, reason=reason, banned_by=by)

        # 杀掉该 IP 的所有活跃会话
        killed = []
        for sess in await self.sessions.get_active_sessions():
            if sess["src_ip"] == ip:
                try:
                    os.kill(sess["sshd_pid"], signal.SIGHUP)
                    killed.append(str(sess["id"]))
                    await self.sessions.close_session(sess["id"], reason="banned")
                except OSError:
                    await self.sessions.close_session(sess["id"], reason="orphaned")

        msg = f"已封禁 {ip}"
        if killed:
            msg += f"，踢掉会话: {', '.join(killed)}"
        return ActionResult(ok=True, message=msg)

    async def unban_ip(self, ip: str) -> ActionResult:
        err = self._validate_ip(ip)
        if err:
            return ActionResult(ok=False, message=err)

        self._run("pfctl", "-a", "ssh-watchdog", "-t", "ssh_bans", "-T", "delete", ip)
        await self.bans.remove_ban(ip)
        return ActionResult(ok=True, message=f"已解封 {ip}")

    # ── kill ──

    async def kill_session(self, session_id: int) -> ActionResult:
        sess = await self.sessions.get_session(session_id)
        if sess is None:
            return ActionResult(ok=False, message="会话不存在")
        if sess["closed_at"] is not None:
            return ActionResult(ok=False, message="会话已结束")

        try:
            os.kill(sess["sshd_pid"], signal.SIGHUP)
        except OSError as exc:
            logger.warning("kill %d 失败: %s", sess["sshd_pid"], exc)

        await self.sessions.close_session(session_id, reason="killed")
        return ActionResult(ok=True, message=f"已踢掉会话 {session_id} (PID {sess['sshd_pid']})")

    # ── stop / start ssh ──

    async def stop_ssh(self) -> ActionResult:
        # 先关 sshd
        rc, out, err = self._run("systemsetup", "-setremotelogin", "off")
        if rc != 0:
            logger.warning("systemsetup 失败，尝试 launchctl bootout")
            rc2, _, err2 = self._run(
                "launchctl", "bootout", "system", "/System/Library/LaunchDaemons/ssh.plist"
            )
            if rc2 != 0:
                return ActionResult(ok=False, message=f"无法关闭 sshd: {err or err2}")

        # 踢掉所有活跃会话
        killed = 0
        for sess in await self.sessions.get_active_sessions():
            try:
                os.kill(sess["sshd_pid"], signal.SIGHUP)
                killed += 1
            except OSError:
                pass
            await self.sessions.close_session(sess["id"], reason="sshd_stopped")

        return ActionResult(ok=True, message=f"sshd 已关闭，踢掉 {killed} 个会话")

    async def start_ssh(self) -> ActionResult:
        rc, out, err = self._run("systemsetup", "-setremotelogin", "on")
        if rc != 0:
            logger.warning("systemsetup 失败，尝试 launchctl bootstrap")
            rc2, _, err2 = self._run(
                "launchctl", "bootstrap", "system", "/System/Library/LaunchDaemons/ssh.plist"
            )
            if rc2 != 0:
                return ActionResult(ok=False, message=f"无法开启 sshd: {err or err2}")
        return ActionResult(ok=True, message="sshd 已开启")

    # ── 启动时恢复 ──

    async def restore_bans_from_db(self) -> ActionResult:
        bans = await self.bans.get_all_bans()
        if not bans:
            return ActionResult(ok=True, message="无需恢复封禁")
        restored = 0
        for ban in bans:
            rc, _, _ = self._run("pfctl", "-a", "ssh-watchdog", "-t", "ssh_bans", "-T", "add", ban["ip"])
            if rc == 0:
                restored += 1
        logger.info("从数据库恢复了 %d/%d 条 pf 封禁", restored, len(bans))
        return ActionResult(ok=True, message=f"已恢复 {restored} 条封禁")
```

- [ ] **步骤 4：跑测试确认通过**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_actions.py -v
```
预期：全部通过

- [ ] **步骤 5：提交**

```bash
git add src/ssh_watchdog/actions.py tests/test_actions.py
git commit -m "feat: 添加动作执行器（ban/unban/kill/stop_ssh/start_ssh）"
```

---

### 任务 8：系统模板文件

**创建文件：** `system/sshrc.sh`、`system/zshrc.snippet.sh`、`system/bashrc.snippet.sh`、`system/dev.chase.ssh-watchdog.plist`、`system/ssh-watchdog.pf.anchor`

- [ ] **步骤 1：写所有系统模板文件**

`system/sshrc.sh`：
```sh
#!/bin/sh
# >>> ssh-watchdog
exec /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook sshrc \
  --ppid "$PPID" --user "$USER" --connection "$SSH_CONNECTION" --tty "$SSH_TTY" \
  </dev/null >/dev/null 2>&1 &
# <<< ssh-watchdog
```

`system/zshrc.snippet.sh`：
```zsh
# >>> ssh-watchdog
if [[ -n $SSH_CONNECTION && -S /var/run/ssh-watchdog.sock ]]; then
  __ssh_watchdog_preexec() {
    /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook cmd \
      --connection "$SSH_CONNECTION" --pid $$ --cmd "$1" \
      </dev/null >/dev/null 2>&1 &!
  }
  preexec_functions+=(__ssh_watchdog_preexec)
fi
# <<< ssh-watchdog
```

`system/bashrc.snippet.sh`：
```bash
# >>> ssh-watchdog
if [ -n "$SSH_CONNECTION" ] && [ -S /var/run/ssh-watchdog.sock ]; then
  __ssh_watchdog_preexec() {
    [ -n "$COMP_LINE" ] && return
    [ "$BASH_COMMAND" = "$PROMPT_COMMAND" ] && return
    /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook cmd \
      --connection "$SSH_CONNECTION" --pid $$ --cmd "$BASH_COMMAND" \
      </dev/null >/dev/null 2>&1 &
  }
  trap '__ssh_watchdog_preexec' DEBUG
fi
# <<< ssh-watchdog
```

`system/dev.chase.ssh-watchdog.plist`：
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>           <string>dev.chase.ssh-watchdog</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/ssh-watchdog/.venv/bin/ssh-watchdog</string>
    <string>daemon</string>
  </array>
  <key>RunAtLoad</key>       <true/>
  <key>KeepAlive</key>       <true/>
  <key>StandardOutPath</key> <string>/var/log/ssh-watchdog/daemon.log</string>
  <key>StandardErrorPath</key><string>/var/log/ssh-watchdog/daemon.log</string>
  <key>ProcessType</key>     <string>Background</string>
</dict>
</plist>
```

`system/ssh-watchdog.pf.anchor`：
```
table <ssh_bans> persist
block in quick proto tcp from <ssh_bans> to any port 22
```

- [ ] **步骤 2：提交**

```bash
git add system/
git commit -m "feat: 添加系统模板文件（sshrc/zshrc/bashrc/plist/pf-anchor）"
```

---

### 任务 9：log stream 订阅 + 解析

**创建文件：** `src/ssh_watchdog/log_stream.py`、`tests/test_log_stream_parser.py`、`tests/fixtures/sshd_log_samples.ndjson`

- [ ] **步骤 1：创建 log stream 样本 fixture**

`tests/fixtures/sshd_log_samples.ndjson`：
```json
{"eventMessage":"Accepted publickey for chase from 1.2.3.4 port 54231 ssh2","processID":12345,"eventType":"logEvent","timestamp":"2026-05-26 14:30:11.123+0800"}
{"eventMessage":"Accepted password for root from 5.6.7.8 port 99999 ssh2","processID":12346,"eventType":"logEvent","timestamp":"2026-05-26 14:31:00.456+0800"}
{"eventMessage":"session opened for user chase by chase(uid=501)","processID":12345,"eventType":"logEvent","timestamp":"2026-05-26 14:30:11.200+0800"}
{"eventMessage":"Transferred: sent 2048, received 1024 bytes","processID":12345,"eventType":"logEvent","timestamp":"2026-05-26 14:35:22.000+0800"}
{"eventMessage":"Disconnected from 1.2.3.4 port 54231","processID":12345,"eventType":"logEvent","timestamp":"2026-05-26 14:35:22.100+0800"}
{"eventMessage":"Connection closed by 5.6.7.8 port 99999","processID":12346,"eventType":"logEvent","timestamp":"2026-05-26 14:36:00.000+0800"}
{"eventMessage":"some random sshd internal message that we should ignore","processID":0,"eventType":"logEvent","timestamp":"2026-05-26 14:30:00.000+0800"}
```

- [ ] **步骤 2：写 log stream 解析测试**

```python
# tests/test_log_stream_parser.py
import json
from pathlib import Path
from ssh_watchdog.log_stream import parse_log_line, LogEvent

FIXTURE = Path(__file__).parent / "fixtures" / "sshd_log_samples.ndjson"


def load_lines():
    with open(FIXTURE) as f:
        return [json.loads(line) for line in f if line.strip()]


class TestParseAccepted:
    def test_publickey(self):
        lines = load_lines()
        accepted = next(l for l in lines if "Accepted publickey" in l["eventMessage"])
        ev = parse_log_line(accepted)
        assert ev is not None
        assert ev.kind == "accepted"
        assert ev.user == "chase"
        assert ev.src_ip == "1.2.3.4"
        assert ev.src_port == 54231
        assert ev.sshd_pid == 12345

    def test_password(self):
        lines = load_lines()
        accepted = next(l for l in lines if "Accepted password" in l["eventMessage"])
        ev = parse_log_line(accepted)
        assert ev is not None
        assert ev.kind == "accepted"
        assert ev.user == "root"
        assert ev.src_ip == "5.6.7.8"


class TestParseOpened:
    def test_session_opened(self):
        lines = load_lines()
        opened = next(l for l in lines if "session opened for user" in l["eventMessage"])
        ev = parse_log_line(opened)
        assert ev is not None
        assert ev.kind == "opened"
        assert ev.user == "chase"
        assert ev.sshd_pid == 12345


class TestParseTransferred:
    def test_transferred(self):
        lines = load_lines()
        transferred = next(l for l in lines if "Transferred" in l["eventMessage"])
        ev = parse_log_line(transferred)
        assert ev is not None
        assert ev.kind == "transferred"
        assert ev.bytes_sent == 2048
        assert ev.bytes_received == 1024


class TestParseDisconnected:
    def test_disconnected(self):
        lines = load_lines()
        dc = next(l for l in lines if "Disconnected from" in l["eventMessage"])
        ev = parse_log_line(dc)
        assert ev is not None
        assert ev.kind == "disconnected"
        assert ev.src_ip == "1.2.3.4"
        assert ev.src_port == 54231

    def test_connection_closed(self):
        lines = load_lines()
        cc = next(l for l in lines if "Connection closed" in l["eventMessage"])
        ev = parse_log_line(cc)
        assert ev is not None
        assert ev.kind == "disconnected"
        assert ev.src_ip == "5.6.7.8"


class TestParseUnknown:
    def test_unknown_message_returns_none(self):
        lines = load_lines()
        unknown = next(l for l in lines if "random sshd internal" in l["eventMessage"])
        ev = parse_log_line(unknown)
        assert ev is None
```

- [ ] **步骤 3：跑测试确认失败**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_log_stream_parser.py -v
```
预期：ModuleNotFoundError

- [ ] **步骤 4：实现 log_stream 模块**

```python
# src/ssh_watchdog/log_stream.py
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass
class LogEvent:
    kind: str  # "accepted" | "opened" | "transferred" | "disconnected"
    user: str = ""
    src_ip: str = ""
    src_port: int = 0
    sshd_pid: int = 0
    bytes_sent: int = 0
    bytes_received: int = 0


# 解析正则（按 spec §4.4 的模式）
_RE_ACCEPTED = re.compile(
    r"Accepted\s+(?:publickey|password|keyboard-interactive)\s+for\s+(\S+)\s+from\s+(\S+)\s+port\s+(\d+)"
)
_RE_OPENED = re.compile(
    r"session opened for user\s+(\S+)"
)
_RE_TRANSFERRED = re.compile(
    r"Transferred:\s+sent\s+(\d+),\s+received\s+(\d+)\s+bytes"
)
_RE_DISCONNECTED = re.compile(
    r"(?:Disconnected from|Connection closed by)\s+(\S+)\s+port\s+(\d+)"
)


def parse_log_line(entry: dict) -> LogEvent | None:
    """解析一条 log stream NDJSON 条目，返回 LogEvent 或 None。"""
    msg = entry.get("eventMessage", "")
    pid = entry.get("processID", 0)

    # Accepted
    m = _RE_ACCEPTED.search(msg)
    if m:
        return LogEvent(
            kind="accepted",
            user=m.group(1),
            src_ip=m.group(2),
            src_port=int(m.group(3)),
            sshd_pid=pid,
        )

    # Session opened
    m = _RE_OPENED.search(msg)
    if m:
        return LogEvent(kind="opened", user=m.group(1), sshd_pid=pid)

    # Transferred
    m = _RE_TRANSFERRED.search(msg)
    if m:
        return LogEvent(
            kind="transferred",
            bytes_sent=int(m.group(1)),
            bytes_received=int(m.group(2)),
            sshd_pid=pid,
        )

    # Disconnected / Connection closed
    m = _RE_DISCONNECTED.search(msg)
    if m:
        return LogEvent(
            kind="disconnected",
            src_ip=m.group(1),
            src_port=int(m.group(2)),
        )

    return None


async def subscribe_log_stream(callback) -> asyncio.Task:
    """订阅 log stream，解析后回调 callback(log_event)。作为 asyncio Task 运行。"""

    async def _run():
        while True:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "log", "stream",
                    "--predicate", "process == 'sshd'",
                    "--style", "ndjson",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                logger.info("log stream 已启动")
                while True:
                    line = await proc.stdout.readline()
                    if not line:
                        break
                    try:
                        import json
                        entry = json.loads(line)
                        ev = parse_log_line(entry)
                        if ev is not None:
                            await callback(ev)
                    except Exception:
                        pass  # 解析失败跳过
                await proc.wait()
                logger.warning("log stream 进程退出，5s 后重试")
            except Exception:
                logger.exception("log stream 异常，5s 后重试")
            await asyncio.sleep(5)

    return asyncio.create_task(_run())
```

- [ ] **步骤 5：跑测试确认通过**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_log_stream_parser.py -v
```
预期：全部通过

- [ ] **步骤 6：提交**

```bash
git add src/ssh_watchdog/log_stream.py tests/test_log_stream_parser.py tests/fixtures/
git commit -m "feat: 添加 log stream 订阅与解析模块"
```

---

### 任务 10：nettop 采样器

**创建文件：** `src/ssh_watchdog/nettop.py`

- [ ] **步骤 1：实现 nettop 采样器**

```python
# src/ssh_watchdog/nettop.py
from __future__ import annotations

import asyncio
import logging
import re
import subprocess

import aiosqlite

from ssh_watchdog.db import SessionRepo

logger = logging.getLogger(__name__)


def sample_bytes(pids: list[int]) -> dict[int, tuple[int, int]]:
    """对给定 PID 列表采样一次 nettop，返回 {pid: (bytes_in, bytes_out)}。
    无法采样的 PID 不出现在结果中。"""
    if not pids:
        return {}

    args = ["nettop", "-P", "-L", "1", "-x", "-J", "bytes_in,bytes_out"]
    for pid in pids:
        args.extend(["-p", str(pid)])

    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=15
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        logger.warning("nettop 执行失败: %s", exc)
        return {}

    output = {}
    for line in result.stdout.splitlines():
        parts = line.strip().split(",")
        if len(parts) >= 3:
            try:
                pid = int(parts[0].strip().split(".")[0])
                bytes_in = int(parts[1].strip())
                bytes_out = int(parts[2].strip())
                output[pid] = (bytes_in, bytes_out)
            except (ValueError, IndexError):
                continue
    return output


async def nettop_loop(db: aiosqlite.Connection, interval: float = 30.0) -> None:
    """每 interval 秒采样一次活跃会话的流量。作为 asyncio Task 运行。"""
    sessions = SessionRepo(db)
    while True:
        try:
            active = await sessions.get_active_sessions()
            pids = [s["sshd_pid"] for s in active if s["sshd_pid"] > 0]
            if pids:
                samples = sample_bytes(pids)
                for sess in active:
                    pid = sess["sshd_pid"]
                    if pid in samples:
                        bi, bo = samples[pid]
                        await sessions.update_bytes(
                            sess["id"], bytes_in=bi, bytes_out=bo, source="nettop"
                        )
        except Exception:
            logger.exception("nettop 采样循环异常")
        await asyncio.sleep(interval)
```

- [ ] **步骤 2：提交**

```bash
git add src/ssh_watchdog/nettop.py
git commit -m "feat: 添加 nettop 流量采样器"
```

---

### 任务 11：Telegram bot（中文通知）

**创建文件：** `src/ssh_watchdog/telegram_bot.py`、`tests/test_telegram_bot.py`

- [ ] **步骤 1：实现 Telegram bot**

```python
# src/ssh_watchdog/telegram_bot.py
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import aiosqlite
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from ssh_watchdog.config import Config
from ssh_watchdog.db import SessionRepo, CommandRepo, BanRepo
from ssh_watchdog.actions import ActionExecutor

logger = logging.getLogger(__name__)

BATCH_INTERVAL = 1.5  # 秒
MAX_MESSAGE_LENGTH = 4000


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _format_duration(seconds: int) -> str:
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def _format_bytes(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def _session_keyboard(session_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔇 静默", callback_data=f"mute:{session_id}"),
            InlineKeyboardButton("⛔ 踢掉", callback_data=f"kill:{session_id}"),
            InlineKeyboardButton("🚫 封禁+踢", callback_data=f"ban:{session_id}"),
        ]
    ])


class TelegramBot:
    def __init__(self, config: Config, db: aiosqlite.Connection):
        self.config = config
        self.db = db
        self.sessions = SessionRepo(db)
        self.commands = CommandRepo(db)
        self.bans = BanRepo(db)
        self.actions = ActionExecutor(db)
        self._app: Application | None = None
        self._pending_edits: dict[int, list[tuple[str, str]]] = {}  # session_id → [(cmd, ran_at)]
        self._batch_task: asyncio.Task | None = None

    # ── 生命周期 ──

    async def start(self) -> None:
        self._app = (
            Application.builder()
            .token(self.config.bot_token)
            .build()
        )
        self._app.add_handler(CommandHandler("start", self._handle_start))
        self._app.add_handler(CommandHandler("sessions", self._handle_sessions))
        self._app.add_handler(CommandHandler("bans", self._handle_bans))
        self._app.add_handler(CommandHandler("unban", self._handle_unban))
        self._app.add_handler(CommandHandler("stop_ssh", self._handle_stop_ssh))
        self._app.add_handler(CommandHandler("start_ssh", self._handle_start_ssh))
        self._app.add_handler(CommandHandler("status", self._handle_status))
        self._app.add_handler(CommandHandler("history", self._handle_history))
        self._app.add_handler(CallbackQueryHandler(self._handle_callback))
        await self._app.initialize()
        await self._app.start()
        await self._app.updater.start_polling(allowed_updates=["message", "callback_query"])
        self._batch_task = asyncio.create_task(self._flush_loop())
        logger.info("Telegram bot 已启动")

    async def stop(self) -> None:
        if self._batch_task:
            self._batch_task.cancel()
        if self._app:
            await self._app.updater.stop()
            await self._app.stop()
            await self._app.shutdown()
        logger.info("Telegram bot 已停止")

    # ── 推送接口（由 router 调用）──

    async def notify_session_open(self, *, session_id: int, user: str,
                                   src_ip: str, src_port: int, tty: str,
                                   opened_at: str) -> None:
        ts = opened_at.split("T")[1].split("+")[0].split("-")[0] if "T" in opened_at else _now()
        text = (
            f"🟢 SSH 新会话\n"
            f"{user} @ {tty}\n"
            f"来源: {src_ip}:{src_port}\n"
            f"时间: {ts}"
        )
        for chat_id in self.config.allowed_chat_ids:
            try:
                msg = await self._app.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_markup=_session_keyboard(session_id),
                )
                await self.sessions.set_tg_message_id(
                    session_id, tg_chat_id=chat_id, tg_message_id=msg.message_id
                )
            except Exception:
                logger.exception("发送会话通知失败")

    async def notify_command(self, *, session_id: int, cmd: str, ran_at: str) -> None:
        ts = ran_at.split("T")[1].split("+")[0].split("-")[0] if "T" in ran_at else _now()
        if session_id not in self._pending_edits:
            self._pending_edits[session_id] = []
        self._pending_edits[session_id].append((cmd, ts))

    async def notify_session_close(self, *, session_id: int, close_reason: str) -> None:
        # 先把残留命令刷出去
        await self._flush_session(session_id, final=True)

        sess = await self.sessions.get_session(session_id)
        if sess is None:
            return

        icon = {"logout": "🔴", "killed": "⚫️", "banned": "🚫"}.get(close_reason, "🔴")
        cmds = await self.commands.get_commands(session_id)
        dur = ""
        if sess["opened_at"] and sess.get("closed_at"):
            try:
                opened = datetime.fromisoformat(sess["opened_at"])
                closed = datetime.fromisoformat(sess["closed_at"])
                dur = _format_duration(int((closed - opened).total_seconds()))
            except ValueError:
                pass

        summary = (
            f"\n{icon} 已关闭 {_now()}"
            f" — {dur}"
            f" — {len(cmds)} 条命令"
            f" — ↑{_format_bytes(sess['bytes_out'])} ↓{_format_bytes(sess['bytes_in'])}"
        )
        if sess.get("tg_chat_id") and sess.get("tg_message_id"):
            try:
                msg = await self._app.bot.edit_message_text(
                    chat_id=sess["tg_chat_id"],
                    message_id=sess["tg_message_id"],
                    text=summary,
                )
            except Exception:
                logger.exception("编辑关闭通知失败")

    # ── 合批逻辑 ──

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(BATCH_INTERVAL)
            sessions = list(self._pending_edits.keys())
            for sid in sessions:
                await self._flush_session(sid, final=False)

    async def _flush_session(self, session_id: int, *, final: bool) -> None:
        pending = self._pending_edits.pop(session_id, [])
        if not pending:
            return
        sess = await self.sessions.get_session(session_id)
        if sess is None:
            return
        if not sess.get("tg_chat_id") or not sess.get("tg_message_id"):
            return

        lines = []
        for cmd, ts in pending:
            lines.append(f"▸ {ts} {cmd}")

        try:
            chat_id = sess["tg_chat_id"]
            msg_id = sess["tg_message_id"]
            current_text = ""
            # 尝试获取当前文本
            try:
                # 我们没法直接获取 message text，简单拼接历史行
                pass
            except Exception:
                pass

            append_text = "\n".join(lines)
            if len(append_text) > MAX_MESSAGE_LENGTH:
                append_text = append_text[:MAX_MESSAGE_LENGTH - 50] + "\n… (已截断，请用 CLI show 查看完整记录)"

            # 发送新消息追加命令（edit 方式需要已知原文本，这里改用 send 追加到 thread）
            new_msg = await self._app.bot.send_message(
                chat_id=chat_id,
                text=append_text,
                reply_to_message_id=msg_id,
            )
        except Exception:
            logger.exception("刷新命令批次失败")

    # ── 鉴权 ──

    def _check_auth(self, update: Update) -> bool:
        chat_id = update.effective_chat.id if update.effective_chat else 0
        allowed = chat_id in self.config.allowed_chat_ids
        if not allowed:
            logger.warning("未授权的 chat_id: %s", chat_id)
        return allowed

    # ── Telegram 命令处理器 ──

    async def _handle_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        await update.message.reply_text("SSH Watchdog 正在运行。使用 /status 查看状态。")

    async def _handle_sessions(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        active = await self.sessions.get_active_sessions()
        if not active:
            await update.message.reply_text("当前没有活跃的 SSH 会话。")
            return
        for s in active:
            text = f"🟢 {s['user']} @ {s['tty']} — {s['src_ip']}:{s['src_port']} — {s['opened_at']}"
            await update.message.reply_text(
                text,
                reply_markup=InlineKeyboardMarkup([
                    [
                        InlineKeyboardButton("⛔ 踢掉", callback_data=f"kill:{s['id']}"),
                        InlineKeyboardButton("🚫 封禁+踢", callback_data=f"ban:{s['id']}"),
                    ]
                ]),
            )

    async def _handle_bans(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        bans = await self.bans.get_all_bans()
        if not bans:
            await update.message.reply_text("当前没有封禁的 IP。")
            return
        for b in bans:
            text = f"🚫 {b['ip']} — {b['reason'] or '无备注'} — {b['banned_at']}"
            await update.message.reply_text(
                text,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ 解封", callback_data=f"unban:{b['ip']}")],
                ]),
            )

    async def _handle_unban(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        args = (context.args or [])
        if not args:
            await update.message.reply_text("用法: /unban <ip>")
            return
        result = await self.actions.unban_ip(args[0])
        await update.message.reply_text(result.message)

    async def _handle_stop_ssh(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        await update.message.reply_text(
            "确定要关闭 SSH 服务吗？所有现有连接都会被踢掉。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⚠️ 确认关闭", callback_data="stop:confirm")],
            ]),
        )

    async def _handle_start_ssh(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        result = await self.actions.start_ssh()
        await update.message.reply_text(result.message)

    async def _handle_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        active = await self.sessions.get_active_sessions()
        bans = await self.bans.get_all_bans()
        text = (
            f"SSH Watchdog 状态\n"
            f"活跃会话: {len(active)}\n"
            f"封禁 IP: {len(bans)}\n"
            f"守护进程: 运行中"
        )
        await update.message.reply_text(text)

    async def _handle_history(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        args = (context.args or [])
        hours = int(args[0]) if args else 24
        sessions = await self.sessions.get_history(since_seconds=hours * 3600)
        if not sessions:
            await update.message.reply_text(f"过去 {hours} 小时没有 SSH 会话记录。")
            return
        lines = [f"过去 {hours} 小时的 SSH 会话:"]
        for s in sessions[:20]:
            status = "🟢" if s["closed_at"] is None else "🔴"
            lines.append(
                f"{status} {s['user']} — {s['src_ip']}:{s['src_port']} "
                f"— {s['cmd_count']} 条命令 — {s['opened_at']}"
            )
        await update.message.reply_text("\n".join(lines))

    async def _handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            await update.callback_query.answer("未授权")
            return
        query = update.callback_query
        data = query.data

        try:
            if data.startswith("kill:"):
                sid = int(data.split(":")[1])
                result = await self.actions.kill_session(sid)
                await query.answer(result.message)
                await query.edit_message_text(f"⛔ {result.message}")

            elif data.startswith("ban:"):
                sid = int(data.split(":")[1])
                sess = await self.sessions.get_session(sid)
                if sess:
                    result = await self.actions.ban_ip(sess["src_ip"], reason="telegram", by="telegram")
                    await query.answer(result.message)
                    await query.edit_message_text(f"🚫 {result.message}")
                else:
                    await query.answer("会话不存在")

            elif data.startswith("mute:"):
                sid = int(data.split(":")[1])
                await self.sessions.set_muted(sid, True)
                await query.answer("已静默本次会话")
                await query.edit_message_text(query.message.text + "\n\n🔇 已静默")

            elif data.startswith("unban:"):
                ip = data.split(":", 1)[1]
                result = await self.actions.unban_ip(ip)
                await query.answer(result.message)
                await query.edit_message_text(f"✅ {result.message}")

            elif data == "stop:confirm":
                result = await self.actions.stop_ssh()
                await query.answer(result.message)
                await query.edit_message_text(f"⚠️ {result.message}")

            else:
                await query.answer("未知操作")

        except Exception:
            logger.exception("处理 callback 失败: %s", data)
            await query.answer("操作失败")
```

- [ ] **步骤 2：写 Telegram bot 测试**

```python
# tests/test_telegram_bot.py
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from ssh_watchdog.telegram_bot import TelegramBot
from ssh_watchdog.config import Config


@pytest.fixture
def config():
    return Config(
        bot_token="test_token",
        allowed_chat_ids=[123456],
    )


@pytest.fixture
async def bot(config):
    import aiosqlite
    from ssh_watchdog.db import init_db
    db = await init_db(":memory:")
    bot = TelegramBot(config, db)
    yield bot
    await db.close()


class TestAuth:
    @pytest.mark.asyncio
    async def test_unauthorized_chat_rejected(self, bot):
        update = MagicMock()
        update.effective_chat.id = 999999
        assert bot._check_auth(update) is False

    @pytest.mark.asyncio
    async def test_authorized_chat_allowed(self, bot):
        update = MagicMock()
        update.effective_chat.id = 123456
        assert bot._check_auth(update) is True


class TestCallbackParsing:
    @pytest.mark.asyncio
    async def test_kill_callback_calls_actions(self, bot):
        from ssh_watchdog.db import SessionRepo
        sid = await SessionRepo(bot.db).open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=12345, tty="ttys003",
        )

        bot.actions.kill_session = AsyncMock()
        bot.actions.kill_session.return_value = MagicMock(ok=True, message="已踢掉")

        query = MagicMock()
        query.data = f"kill:{sid}"
        update = MagicMock()
        update.effective_chat.id = 123456
        update.callback_query = query

        await bot._handle_callback(update, None)
        bot.actions.kill_session.assert_called_once_with(sid)


class TestCommandBatching:
    @pytest.mark.asyncio
    async def test_pending_edits_accumulate(self, bot):
        await bot.notify_command(session_id=1, cmd="ls", ran_at="14:30:01")
        await bot.notify_command(session_id=1, cmd="pwd", ran_at="14:30:02")
        assert len(bot._pending_edits[1]) == 2
        assert bot._pending_edits[1][0] == ("ls", "14:30:01")
        assert bot._pending_edits[1][1] == ("pwd", "14:30:02")
```

- [ ] **步骤 3：跑测试确认通过**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/test_telegram_bot.py -v
```
预期：全部通过

- [ ] **步骤 4：提交**

```bash
git add src/ssh_watchdog/telegram_bot.py tests/test_telegram_bot.py
git commit -m "feat: 添加 Telegram bot（中文通知、InlineKeyboard、1.5s 合批）"
```

---

### 任务 12：CLI 入口

**创建文件：** `src/ssh_watchdog/cli.py`

- [ ] **步骤 1：实现 CLI**

```python
# src/ssh_watchdog/cli.py
from __future__ import annotations

import argparse
import json
import os
import socket
import sys

SOCKET_PATH = "/var/run/ssh-watchdog.sock"
SEND_TIMEOUT = 5.0


def _send_admin_frame(kind: str, **kwargs) -> dict:
    """向守护进程发送 admin 帧并等待响应。"""
    payload = {"kind": kind, **kwargs}
    line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(SEND_TIMEOUT)
        sock.connect(SOCKET_PATH)
        sock.sendall(line)
        sock.shutdown(socket.SHUT_WR)
        buf = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        sock.close()
        return json.loads(buf.decode("utf-8"))
    except FileNotFoundError:
        print("错误: 守护进程未运行（socket 不存在）", file=sys.stderr)
        print("提示: 用 sudo launchctl kickstart system/dev.chase.ssh-watchdog 启动", file=sys.stderr)
        sys.exit(1)
    except (ConnectionRefusedError, OSError) as exc:
        print(f"错误: 无法连接到守护进程: {exc}", file=sys.stderr)
        sys.exit(1)


def _print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_ban(args):
    _send_admin_frame("admin.ban", ip=args.ip, reason=args.reason or "", by="cli")
    print(f"已封禁 {args.ip}")


def cmd_unban(args):
    _send_admin_frame("admin.unban", ip=args.ip)
    print(f"已解封 {args.ip}")


def cmd_bans(args):
    resp = _send_admin_frame("admin.bans")
    if resp.get("ok"):
        bans = resp.get("data", [])
        if not bans:
            print("当前没有封禁的 IP。")
            return
        for b in bans:
            print(f"  {b['ip']}  —  {b['reason'] or '无备注'}  —  {b['banned_at']}")
    else:
        print(f"错误: {resp.get('error')}")


def cmd_sessions(args):
    resp = _send_admin_frame("admin.sessions")
    if resp.get("ok"):
        sessions = resp.get("data", [])
        if not sessions:
            print("当前没有活跃的 SSH 会话。")
            return
        for s in sessions:
            status = "🟢" if s.get("closed_at") is None else "🔴"
            print(
                f"  {status} #{s['id']}  {s['user']} @ {s['tty']}  "
                f"来自 {s['src_ip']}:{s['src_port']}  "
                f"打开于 {s['opened_at']}  "
                f"↑{s['bytes_out']}B ↓{s['bytes_in']}B"
            )
    else:
        print(f"错误: {resp.get('error')}")


def cmd_history(args):
    import re
    m = re.match(r"(\d+)\s*(h|hour|hours|d|day|days)?", args.since or "24h")
    hours = 24
    if m:
        val = int(m.group(1))
        unit = m.group(2) or "h"
        if unit.startswith("d"):
            hours = val * 24
        else:
            hours = val
    secs = hours * 3600
    resp = _send_admin_frame("admin.history", since_seconds=secs)
    if resp.get("ok"):
        sessions = resp.get("data", [])
        if not sessions:
            print(f"过去 {hours} 小时没有 SSH 会话记录。")
            return
        for s in sessions:
            status = "🟢" if s.get("closed_at") is None else "🔴"
            print(
                f"  {status} #{s['id']}  {s['user']}  "
                f"{s['src_ip']}:{s['src_port']}  "
                f"{s['cmd_count']} 条命令  "
                f"{s['opened_at']}"
            )
    else:
        print(f"错误: {resp.get('error')}")


def cmd_show(args):
    resp = _send_admin_frame("admin.show", session_id=args.session_id)
    if resp.get("ok"):
        s = resp.get("data", {})
        print(f"会话 #{s['id']}")
        print(f"  用户: {s['user']}")
        print(f"  来源: {s['src_ip']}:{s['src_port']}")
        print(f"  TTY:  {s.get('tty', '-')}")
        print(f"  打开: {s['opened_at']}")
        print(f"  关闭: {s.get('closed_at', '进行中')}")
        print(f"  流量: ↑{s['bytes_out']}B ↓{s['bytes_in']}B  ({s.get('bytes_source', '-')})")
        print(f"  命令:")
        for c in s.get("commands", []):
            print(f"    {c['ran_at']}  {c['cmd']}")
    else:
        print(f"错误: {resp.get('error')}")


def cmd_mute(args):
    _send_admin_frame("admin.mute", session_id=args.session_id)
    print(f"已静默会话 {args.session_id}")


def cmd_unmute(args):
    _send_admin_frame("admin.unmute", session_id=args.session_id)
    print(f"已取消静默会话 {args.session_id}")


def cmd_stop_ssh(args):
    resp = _send_admin_frame("admin.stop_ssh")
    print(resp.get("data", resp.get("error", "")))


def cmd_start_ssh(args):
    resp = _send_admin_frame("admin.start_ssh")
    print(resp.get("data", resp.get("error", "")))


def cmd_status(args):
    resp = _send_admin_frame("admin.status")
    if resp.get("ok"):
        d = resp.get("data", {})
        print(f"守护进程: 运行中 (socket: {SOCKET_PATH})")
        print(f"活跃会话: {d.get('active_sessions', 0)}")
        print(f"封禁 IP:  {d.get('total_bans', 0)}")
    else:
        print(f"错误: {resp.get('error')}")


def cmd_hook(args):
    """hook 子命令：fire-and-forget，不等待响应。"""
    from ssh_watchdog.hooks import hook_sshrc, hook_cmd
    if args.hook_type == "sshrc":
        hook_sshrc(ppid=args.ppid, user=args.user, connection=args.connection, tty=args.tty)
    elif args.hook_type == "cmd":
        hook_cmd(connection=args.connection, pid=args.pid, cmd=args.cmd)


def cmd_daemon(args):
    """启动守护进程。"""
    from ssh_watchdog.daemon import main as daemon_main
    daemon_main()


def cmd_setup(args):
    """交互式安装（占位，等 installer.py 实现）。"""
    print("TODO: setup 安装流程，等 installer.py 实现后再补。")
    print("请先用 system/ 下的模板手动安装。")


def cmd_uninstall(args):
    """卸载（占位）。"""
    print("TODO: uninstall 流程。")


def main():
    parser = argparse.ArgumentParser(prog="ssh-watchdog", description="SSH 监控与 Telegram 通知")
    sub = parser.add_subparsers(dest="command")

    # daemon
    sub.add_parser("daemon", help="启动守护进程").set_defaults(func=cmd_daemon)

    # hook
    hook_p = sub.add_parser("hook", help="shell hook（由 sshrc/zshrc 调用）")
    hook_sub = hook_p.add_subparsers(dest="hook_type")
    sshrc_p = hook_sub.add_parser("sshrc")
    sshrc_p.add_argument("--ppid", type=int, required=True)
    sshrc_p.add_argument("--user", required=True)
    sshrc_p.add_argument("--connection", required=True)
    sshrc_p.add_argument("--tty", required=True)
    sshrc_p.set_defaults(func=cmd_hook)
    cmd_p = hook_sub.add_parser("cmd")
    cmd_p.add_argument("--connection", required=True)
    cmd_p.add_argument("--pid", type=int, required=True)
    cmd_p.add_argument("--cmd", required=True)
    cmd_p.set_defaults(func=cmd_hook)

    # setup / uninstall
    sub.add_parser("setup").set_defaults(func=cmd_setup)
    sub.add_parser("uninstall").set_defaults(func=cmd_uninstall)

    # ban / unban / bans
    ban_p = sub.add_parser("ban")
    ban_p.add_argument("ip")
    ban_p.add_argument("--reason")
    ban_p.set_defaults(func=cmd_ban)

    unban_p = sub.add_parser("unban")
    unban_p.add_argument("ip")
    unban_p.set_defaults(func=cmd_unban)

    sub.add_parser("bans").set_defaults(func=cmd_bans)

    # sessions / history / show
    sub.add_parser("sessions").set_defaults(func=cmd_sessions)

    hist_p = sub.add_parser("history")
    hist_p.add_argument("--since", default="24h")
    hist_p.set_defaults(func=cmd_history)

    show_p = sub.add_parser("show")
    show_p.add_argument("session_id", type=int)
    show_p.set_defaults(func=cmd_show)

    # mute / unmute
    mute_p = sub.add_parser("mute")
    mute_p.add_argument("session_id", type=int)
    mute_p.set_defaults(func=cmd_mute)

    unmute_p = sub.add_parser("unmute")
    unmute_p.add_argument("session_id", type=int)
    unmute_p.set_defaults(func=cmd_unmute)

    # stop-ssh / start-ssh / status
    sub.add_parser("stop-ssh").set_defaults(func=cmd_stop_ssh)
    sub.add_parser("start-ssh").set_defaults(func=cmd_start_ssh)
    sub.add_parser("status").set_defaults(func=cmd_status)

    args = parser.parse_args()
    if not hasattr(args, "func"):
        parser.print_help()
        sys.exit(1)
    args.func(args)


if __name__ == "__main__":
    main()
```

- [ ] **步骤 2：验证 CLI 能解析所有子命令**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run ssh-watchdog --help && uv run ssh-watchdog status 2>&1 || true
```
预期：`--help` 打印所有子命令；`status` 报 socket 找不到（daemon 没跑，正常）。

- [ ] **步骤 3：提交**

```bash
git add src/ssh_watchdog/cli.py
git commit -m "feat: 添加 CLI 入口（全部子命令）"
```

---

### 任务 13：安装器（setup / uninstall）

**创建文件：** `src/ssh_watchdog/installer.py`

- [ ] **步骤 1：实现安装器**

```python
# src/ssh_watchdog/installer.py
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
SYSTEM_DIR = PROJECT_ROOT / "system"

MARKER_START = "# >>> ssh-watchdog"
MARKER_END = "# <<< ssh-watchdog"

INSTALL_PATHS = {
    "sshrc": "/etc/ssh/sshrc",
    "zshrc": "/etc/zshrc",
    "bashrc": "/etc/bashrc",
    "sshd_config": "/etc/ssh/sshd_config",
    "pf_conf": "/etc/pf.conf",
    "pf_anchor": "/etc/pf.anchors/ssh-watchdog",
    "plist": "/Library/LaunchDaemons/dev.chase.ssh-watchdog.plist",
    "app_dir": "/opt/ssh-watchdog",
    "config_dir": "/etc/ssh-watchdog",
    "data_dir": "/var/lib/ssh-watchdog",
    "log_dir": "/var/log/ssh-watchdog",
    "config_file": "/etc/ssh-watchdog/config.toml",
}


def _append_with_marker(filepath: str, content: str) -> None:
    """在文件末尾用 marker 包起来追加内容。如果已有 marker 块则先移除。"""
    path = Path(filepath)
    original = path.read_text() if path.exists() else ""
    # 移除已有的 marker 块
    lines = original.splitlines()
    out_lines = []
    skip = False
    for line in lines:
        if line.strip() == MARKER_START:
            skip = True
            continue
        elif line.strip() == MARKER_END:
            skip = False
            continue
        if not skip:
            out_lines.append(line)

    cleaned = "\n".join(out_lines).rstrip()
    new_content = cleaned + f"\n\n{MARKER_START}\n{content}\n{MARKER_END}\n"
    path.write_text(new_content)


def _remove_marker_block(filepath: str) -> None:
    """从文件中移除 marker 块。"""
    path = Path(filepath)
    if not path.exists():
        return
    lines = path.read_text().splitlines()
    out_lines = []
    skip = False
    for line in lines:
        if line.strip() == MARKER_START:
            skip = True
            continue
        elif line.strip() == MARKER_END:
            skip = False
            continue
        if not skip:
            out_lines.append(line)
    path.write_text("\n".join(out_lines).rstrip() + "\n")


def setup() -> None:
    """交互式安装 ssh-watchdog。需要 root 权限。"""
    if os.geteuid() != 0:
        print("安装需要 root 权限，请用 sudo 运行。")
        sys.exit(1)

    # 1. 收集配置
    from ssh_watchdog.config import Config
    try:
        cfg = Config.from_env()
        print(f"从环境变量读取到 bot token: {cfg.bot_token[:10]}...")
    except ValueError:
        token = input("请输入 Telegram bot token: ").strip()
        chat_ids_str = input("请输入允许的 chat_id（逗号分隔）: ").strip()
        chat_ids = [int(x.strip()) for x in chat_ids_str.split(",") if x.strip()]
        cfg = Config(bot_token=token, allowed_chat_ids=chat_ids)

    # 2. 部署项目文件
    app_dir = Path(INSTALL_PATHS["app_dir"])
    if app_dir.exists():
        shutil.rmtree(app_dir)
    shutil.copytree(PROJECT_ROOT, app_dir, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".env", "tests"))
    subprocess.run(["uv", "sync", "--frozen"], cwd=app_dir, check=True)

    # 3. 写配置
    config_dir = Path(INSTALL_PATHS["config_dir"])
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = Path(INSTALL_PATHS["config_file"])
    config_path.write_text(
        f'[telegram]\nbot_token = "{cfg.bot_token}"\nallowed_chat_ids = {cfg.allowed_chat_ids}\n\n'
        f'[daemon]\nsocket_path = "{cfg.socket_path}"\ndb_path = "{cfg.db_path}"\nlog_path = "{cfg.log_path}"\n'
    )
    config_path.chmod(0o600)

    # 4. 创建运行时目录
    for d in [INSTALL_PATHS["data_dir"], INSTALL_PATHS["log_dir"]]:
        Path(d).mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)

    # 5. 写系统文件
    sshrc_content = (SYSTEM_DIR / "sshrc.sh").read_text()
    _append_with_marker(INSTALL_PATHS["sshrc"], sshrc_content)

    zshrc_content = (SYSTEM_DIR / "zshrc.snippet.sh").read_text()
    _append_with_marker(INSTALL_PATHS["zshrc"], zshrc_content)

    bashrc_content = (SYSTEM_DIR / "bashrc.snippet.sh").read_text()
    _append_with_marker(INSTALL_PATHS["bashrc"], bashrc_content)

    _append_with_marker(INSTALL_PATHS["sshd_config"], "LogLevel VERBOSE")

    # 6. pf anchor
    pf_anchor_content = (SYSTEM_DIR / "ssh-watchdog.pf.anchor").read_text()
    Path(INSTALL_PATHS["pf_anchor"]).parent.mkdir(parents=True, exist_ok=True)
    Path(INSTALL_PATHS["pf_anchor"]).write_text(pf_anchor_content)

    pf_ref = 'anchor "ssh-watchdog"\nload anchor "ssh-watchdog" from "/etc/pf.anchors/ssh-watchdog"'
    _append_with_marker(INSTALL_PATHS["pf_conf"], pf_ref)

    subprocess.run(["pfctl", "-f", "/etc/pf.conf"], check=False)

    # 7. LaunchDaemon
    plist_content = (SYSTEM_DIR / "dev.chase.ssh-watchdog.plist").read_text()
    Path(INSTALL_PATHS["plist"]).write_text(plist_content)

    subprocess.run(["launchctl", "bootstrap", "system", INSTALL_PATHS["plist"]], check=False)
    subprocess.run(["launchctl", "kickstart", "-k", "system/com.openssh.sshd"], check=False)

    print("安装完成！用 ssh-watchdog status 检查状态。")


def uninstall() -> None:
    """卸载 ssh-watchdog。"""
    if os.geteuid() != 0:
        print("卸载需要 root 权限，请用 sudo 运行。")
        sys.exit(1)

    # 停止 daemon
    subprocess.run(["launchctl", "bootout", "system/dev.chase.ssh-watchdog"], check=False)

    # 移除 marker 块
    for key in ["sshrc", "zshrc", "bashrc", "sshd_config", "pf_conf"]:
        _remove_marker_block(INSTALL_PATHS[key])

    # 移除文件
    for key in ["plist", "pf_anchor"]:
        p = Path(INSTALL_PATHS[key])
        if p.exists():
            p.unlink()

    subprocess.run(["pfctl", "-f", "/etc/pf.conf"], check=False)

    # 重载 sshd
    subprocess.run(["launchctl", "kickstart", "-k", "system/com.openssh.sshd"], check=False)

    # 删目录
    for key in ["app_dir", "config_dir", "data_dir"]:
        p = Path(INSTALL_PATHS[key])
        if p.exists():
            keep = input(f"删除 {p}？[y/N] ").strip().lower()
            if keep == "y":
                shutil.rmtree(p)

    print("卸载完成。")
```

- [ ] **步骤 2：打通 CLI 入口**

修改 `src/ssh_watchdog/cli.py` 中 `cmd_setup` 和 `cmd_uninstall` 两个函数，把它们换成真正的实现：

```python
def cmd_setup(args):
    """交互式安装。"""
    from ssh_watchdog.installer import setup
    setup()


def cmd_uninstall(args):
    """卸载。"""
    from ssh_watchdog.installer import uninstall
    uninstall()
```

- [ ] **步骤 3：提交**

```bash
git add src/ssh_watchdog/installer.py
git commit -m "feat: 添加 installer（marker 方式安装/卸载）"
```

---

### 任务 14：集成测试

**创建文件：** `tests/integration/test_end_to_end.py`

- [ ] **步骤 1：写集成测试**

```python
# tests/integration/test_end_to_end.py
import asyncio
import json
import os
import signal
import tempfile
from pathlib import Path

import pytest


@pytest.fixture
async def daemon_env(monkeypatch, tmp_path):
    """启动一个测试用的 daemon 实例，所有外部命令被 fake 替换。"""
    import aiosqlite
    from ssh_watchdog.config import Config
    from ssh_watchdog.db import init_db
    from ssh_watchdog.actions import ActionExecutor
    from ssh_watchdog.router import EventRouter
    from ssh_watchdog.socket_server import create_unix_server, shutdown_server

    socket_path = str(tmp_path / "test.sock")
    db_path = str(tmp_path / "test.db")

    config = Config(
        bot_token="test_token",
        allowed_chat_ids=[123],
        socket_path=socket_path,
        db_path=db_path,
    )

    # Fake subprocess
    def fake_run(args, **kwargs):
        import subprocess
        return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr("os.kill", lambda pid, sig: None)

    db = await init_db(db_path)
    actions = ActionExecutor(db)
    router = EventRouter(db, actions, telegram=None)
    server = await create_unix_server(socket_path, router.handle)

    yield {
        "config": config,
        "db": db,
        "socket_path": socket_path,
        "router": router,
        "server": server,
    }

    await shutdown_server(server)
    await db.close()


class TestEndToEnd:
    @pytest.mark.asyncio
    async def test_session_open_and_cmd_flow(self, daemon_env):
        """模拟 sshrc → cmd → close 完整流程。"""
        import socket as sock_mod

        def send_frame(data: dict) -> dict | None:
            s = sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_STREAM)
            s.settimeout(5)
            s.connect(daemon_env["socket_path"])
            line = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
            s.sendall(line)
            s.shutdown(sock_mod.SHUT_WR)
            buf = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            s.close()
            if buf:
                return json.loads(buf.decode("utf-8"))
            return None

        # Step 1: session.open
        resp = send_frame({
            "kind": "session.open",
            "ts": "2026-05-26T14:30:11+00:00",
            "user": "chase",
            "ssh_conn": "1.2.3.4 54231 192.168.1.10 22",
            "tty": "ttys003",
            "sshd_pid": 12345,
        })
        # fire-and-forget，无响应
        assert resp is None

        # 验证数据库
        from ssh_watchdog.db import SessionRepo
        sessions = await SessionRepo(daemon_env["db"]).get_active_sessions()
        assert len(sessions) == 1
        assert sessions[0]["user"] == "chase"

        # Step 2: cmd
        resp = send_frame({
            "kind": "cmd",
            "ts": "2026-05-26T14:30:13+00:00",
            "ssh_conn": "1.2.3.4 54231 192.168.1.10 22",
            "shell_pid": 12350,
            "cmd": "ls -la",
        })
        assert resp is None

        from ssh_watchdog.db import CommandRepo
        cmds = await CommandRepo(daemon_env["db"]).get_commands(1)
        assert len(cmds) == 1
        assert cmds[0]["cmd"] == "ls -la"

        # Step 3: session.close
        resp = send_frame({
            "kind": "session.close",
            "ts": "2026-05-26T14:35:22+00:00",
            "ssh_conn": "1.2.3.4 54231 192.168.1.10 22",
            "sshd_pid": 12345,
        })
        assert resp is None

        active = await SessionRepo(daemon_env["db"]).get_active_sessions()
        assert len(active) == 0

    @pytest.mark.asyncio
    async def test_admin_ban_flow(self, daemon_env):
        """测试 admin.ban → db 写入。"""
        import socket as sock_mod

        def send_frame(data: dict) -> dict:
            s = sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_STREAM)
            s.settimeout(5)
            s.connect(daemon_env["socket_path"])
            line = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
            s.sendall(line)
            s.shutdown(sock_mod.SHUT_WR)
            buf = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            s.close()
            return json.loads(buf.decode("utf-8"))

        resp = send_frame({
            "kind": "admin.ban",
            "ip": "5.6.7.8",
            "reason": "test",
            "by": "cli",
        })
        assert resp["ok"] is True

        from ssh_watchdog.db import BanRepo
        bans = await BanRepo(daemon_env["db"]).get_all_bans()
        assert len(bans) == 1
        assert bans[0]["ip"] == "5.6.7.8"

    @pytest.mark.asyncio
    async def test_admin_status(self, daemon_env):
        """测试 admin.status。"""
        import socket as sock_mod

        def send_frame(data: dict) -> dict:
            s = sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_STREAM)
            s.settimeout(5)
            s.connect(daemon_env["socket_path"])
            line = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
            s.sendall(line)
            s.shutdown(sock_mod.SHUT_WR)
            buf = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            s.close()
            return json.loads(buf.decode("utf-8"))

        resp = send_frame({"kind": "admin.status"})
        assert resp["ok"] is True
        assert "active_sessions" in resp["data"]
```

- [ ] **步骤 2：跑集成测试**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest tests/integration/test_end_to_end.py -v
```
预期：全部通过

- [ ] **步骤 3：提交**

```bash
git add tests/integration/
git commit -m "test: 添加端到端集成测试"
```

---

### 任务 15：daemon 中集成 log stream / nettop / telegram

- [ ] **步骤 1：更新 daemon.py，集成所有子模块**

修改 `src/ssh_watchdog/daemon.py` 的 `run_daemon` 函数：

```python
async def run_daemon(config: Config) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    db = await init_db(config.db_path)

    from ssh_watchdog.actions import ActionExecutor
    actions = ActionExecutor(db)

    # 启动时恢复
    await actions.restore_bans_from_db()
    from ssh_watchdog.db import SessionRepo
    orphan_count = await SessionRepo(db).close_orphaned_sessions()
    if orphan_count:
        logger.info("清理了 %d 个孤儿会话", orphan_count)

    # 启动 Telegram bot
    from ssh_watchdog.telegram_bot import TelegramBot
    telegram = TelegramBot(config, db)
    await telegram.start()

    # 路由
    router = EventRouter(db, actions, telegram)

    # Socket 服务端
    from ssh_watchdog.socket_server import create_unix_server, shutdown_server
    server = await create_unix_server(config.socket_path, router.handle)

    # 启动 log stream（给 router 喂兜底事件）
    from ssh_watchdog.log_stream import subscribe_log_stream

    async def _on_log_event(ev):
        from ssh_watchdog.db import SessionRepo as SR
        if ev.kind == "accepted":
            # 只有当 sshrc 没给我们发 session.open 时才用它（去重靠 ssh_conn）
            existing = await SR(db).find_by_ssh_conn(ev.src_ip, ev.src_port)
            if existing is None:
                await router.handle({
                    "kind": "session.open",
                    "ts": "",
                    "user": ev.user,
                    "ssh_conn": f"{ev.src_ip} {ev.src_port} 0.0.0.0 22",
                    "tty": "(non-interactive)",
                    "sshd_pid": ev.sshd_pid,
                })
        elif ev.kind == "transferred":
            # 更新字节数（最终值）
            active = await SR(db).get_active_sessions()
            for s in active:
                if s["sshd_pid"] == ev.sshd_pid:
                    await SR(db).update_bytes(
                        s["id"],
                        bytes_in=ev.bytes_received,
                        bytes_out=ev.bytes_sent,
                        source="sshd_verbose",
                    )
        elif ev.kind == "disconnected":
            existing = await SR(db).find_by_ssh_conn(ev.src_ip, ev.src_port)
            if existing:
                await router.handle({
                    "kind": "session.close",
                    "ts": "",
                    "ssh_conn": f"{ev.src_ip} {ev.src_port} 0.0.0.0 22",
                    "sshd_pid": existing["sshd_pid"],
                })

    log_stream_task = await subscribe_log_stream(_on_log_event)

    # 启动 nettop 采样
    from ssh_watchdog.nettop import nettop_loop
    nettop_task = asyncio.create_task(nettop_loop(db))

    # 优雅退出
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _on_signal():
        logger.info("收到终止信号，正在关闭...")
        stop_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _on_signal)

    await stop_event.wait()

    # 关闭
    log_stream_task.cancel()
    nettop_task.cancel()
    await telegram.stop()
    await shutdown_server(server)
    await db.close()
    logger.info("守护进程已退出")
```

- [ ] **步骤 2：跑全部测试确保没有回退**

```bash
cd /Volumes/Extra/Workspace/personal/ssh-watchdog && uv run pytest -v
```
预期：全部通过

- [ ] **步骤 3：提交**

```bash
git add src/ssh_watchdog/daemon.py
git commit -m "feat: daemon 集成 log stream/nettop/telegram 全部子模块"
```

---

### 任务 16：手动验收清单

以下验收项需要在 macOS 上依次验证（不在 CI 中跑）：

- [ ] 1. 从另一台机器 ssh 进来，Telegram 5s 内收到中文通知"SSH 新会话"
- [ ] 2. 在 SSH 会话内敲命令，Telegram 看到命令追加
- [ ] 3. 在 desktop 终端敲命令，**不**触发推送
- [ ] 4. 点 Telegram 按钮"静默"——命令不再推送，断开重连后恢复
- [ ] 5. 点"踢掉"——连接断开，CLI `sessions` 看不到
- [ ] 6. 点"封禁+踢"——断开后重新 ssh 同一 IP 被 pf 拦截
- [ ] 7. `/stop_ssh`——新连接 Connection refused；`/start_ssh` 恢复
- [ ] 8. CLI `ssh-watchdog history --since 1h` 列表正确，`show <id>` 命令时间线正确
- [ ] 9. 重启 mac，daemon 自启，pf 永封表自动恢复
- [ ] 10. sftp 一次：会话开关捕获，命令确实缺席（按设计如此）

---

### 已知限制

- fish/csh 无命令钩子（仅会话级通知）
- sftp / `ssh host cmd` 命令明细缺失
- 不做终端 IO 录制
- 不做命令内容脱敏（spec §10.5 已声明为刻意取舍）
