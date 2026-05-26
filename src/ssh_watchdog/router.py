from __future__ import annotations

import logging
from typing import Any, Optional

import aiosqlite

from ssh_watchdog.db import SessionRepo, CommandRepo, BanRepo, MetaRepo

logger = logging.getLogger(__name__)


class EventRouter:
    def __init__(self, db: aiosqlite.Connection, actions: Any, telegram: Any = None):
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

    # -- hook frames (fire-and-forget, return None) --

    async def _session_open(self, frame: dict) -> None:
        ssh_conn = frame.get("ssh_conn", "")
        parts = ssh_conn.split()
        if len(parts) != 4:
            logger.warning("session.open: invalid ssh_conn: %s", ssh_conn)
            return
        src_ip, src_port_str, dst_ip, dst_port_str = parts
        src_port = int(src_port_str)
        dst_port = int(dst_port_str)

        existing = await self.sessions.find_by_ssh_conn(src_ip, src_port)
        if existing is not None:
            logger.info("session.open: dedup skip for %s:%s", src_ip, src_port)
            return
        logger.info("session.open: creating session for %s@%s:%s", frame.get("user"), src_ip, src_port)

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
            logger.info("session.close: no active session for %s:%s", src_ip, src_port)
            return
        logger.info("session.close: closing session #%s for %s:%s", session["id"], src_ip, src_port)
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

    # -- admin frames (return response) --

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
