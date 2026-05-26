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
