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
