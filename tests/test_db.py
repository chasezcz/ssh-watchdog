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
