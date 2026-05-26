# tests/integration/test_end_to_end.py
import asyncio
import json
import os
import signal
import socket as sock_mod
import tempfile
from pathlib import Path

import pytest


def _send_frame_sync(socket_path: str, data: dict) -> dict | None:
    """Send a frame over a Unix socket and optionally read a response.
    Runs in a thread so it doesn't block the event loop."""
    s = sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_STREAM)
    s.settimeout(5)
    s.connect(socket_path)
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


async def send_frame(socket_path: str, data: dict) -> dict | None:
    """Async wrapper: runs blocking socket I/O in a thread."""
    return await asyncio.to_thread(_send_frame_sync, socket_path, data)


@pytest.fixture
async def daemon_env(monkeypatch, tmp_path):
    """启动一个测试用的 daemon 实例，所有外部命令被 fake 替换。"""
    from ssh_watchdog.config import Config
    from ssh_watchdog.db import init_db
    from ssh_watchdog.actions import ActionExecutor
    from ssh_watchdog.router import EventRouter
    from ssh_watchdog.socket_server import create_unix_server, shutdown_server

    # Use /tmp for socket path to stay within macOS 104-byte AF_UNIX limit
    sock_dir = tempfile.mkdtemp(prefix="sw-e2e-")
    socket_path = os.path.join(sock_dir, "test.sock")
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

    # Clean up socket and its temp directory
    if os.path.exists(socket_path):
        os.unlink(socket_path)
    if os.path.exists(sock_dir):
        os.rmdir(sock_dir)


class TestEndToEnd:
    @pytest.mark.asyncio
    async def test_session_open_and_cmd_flow(self, daemon_env):
        """模拟 sshrc → cmd → close 完整流程。"""
        sp = daemon_env["socket_path"]

        # Step 1: session.open
        resp = await send_frame(sp, {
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
        resp = await send_frame(sp, {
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
        resp = await send_frame(sp, {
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
        sp = daemon_env["socket_path"]

        resp = await send_frame(sp, {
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
        sp = daemon_env["socket_path"]

        resp = await send_frame(sp, {"kind": "admin.status"})
        assert resp["ok"] is True
        assert "active_sessions" in resp["data"]
