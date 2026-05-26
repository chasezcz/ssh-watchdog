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

    async def find_by_sshd_pid(self, sshd_pid: int) -> dict | None:
        cursor = await self.db.execute(
            """SELECT * FROM sessions
               WHERE sshd_pid = ? AND closed_at IS NULL
               ORDER BY opened_at DESC LIMIT 1""",
            (sshd_pid,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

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
