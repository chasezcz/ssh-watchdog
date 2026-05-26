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
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        update = MagicMock()
        update.effective_chat.id = 123456
        update.callback_query = query

        await bot._handle_callback(update, None)
        bot.actions.kill_session.assert_called_once_with(sid)


class TestCommandBatching:
    @pytest.mark.asyncio
    async def test_pending_edits_accumulate(self, bot):
        await bot.notify_command(session_id=1, cmd="ls", ran_at="2026-05-26T14:30:01+00:00")
        await bot.notify_command(session_id=1, cmd="pwd", ran_at="2026-05-26T14:30:02+00:00")
        assert len(bot._pending_edits[1]) == 2
        assert bot._pending_edits[1][0] == ("ls", "14:30:01")
        assert bot._pending_edits[1][1] == ("pwd", "14:30:02")


class TestNotifySessionOpen:
    @pytest.mark.asyncio
    async def test_sends_chinese_message_with_keyboard(self, bot):
        bot._app = MagicMock()
        bot._app.bot.send_message = AsyncMock()
        bot._app.bot.send_message.return_value = MagicMock(message_id=42)

        await bot.notify_session_open(
            session_id=1, user="chase",
            src_ip="1.2.3.4", src_port=54231,
            tty="ttys003", opened_at="2026-05-26T14:30:11+00:00",
        )

        bot._app.bot.send_message.assert_called_once()
        call_kwargs = bot._app.bot.send_message.call_args
        text = call_kwargs.kwargs.get("text") or call_kwargs[1].get("text") or call_kwargs[0][1] if len(call_kwargs[0]) > 1 else call_kwargs.kwargs["text"]
        # Check Chinese text content
        assert "SSH 新会话" in str(call_kwargs)
        assert "chase" in str(call_kwargs)
        assert "1.2.3.4" in str(call_kwargs)


class TestNotifySessionClose:
    @pytest.mark.asyncio
    async def test_close_formats_chinese_summary(self, bot):
        from ssh_watchdog.db import SessionRepo
        sid = await SessionRepo(bot.db).open_session(
            user="chase", src_ip="1.2.3.4", src_port=54231,
            dst_ip="192.168.1.10", dst_port=22, sshd_pid=12345, tty="ttys003",
        )
        await bot.sessions.set_tg_message_id(sid, tg_chat_id=123456, tg_message_id=99)
        await bot.sessions.close_session(sid, reason="logout")

        bot._app = MagicMock()
        bot._app.bot.edit_message_text = AsyncMock()

        await bot.notify_session_close(session_id=sid, close_reason="logout")

        bot._app.bot.edit_message_text.assert_called_once()
        call_kwargs = str(bot._app.bot.edit_message_text.call_args)
        # Verify Chinese characters in the close notification
        assert "已关闭" in call_kwargs
        assert "条命令" in call_kwargs


class TestFormatHelpers:
    def test_format_duration(self):
        from ssh_watchdog.telegram_bot import _format_duration
        assert _format_duration(30) == "30s"
        assert _format_duration(90) == "1m30s"
        assert _format_duration(3661) == "1h01m01s"

    def test_format_bytes(self):
        from ssh_watchdog.telegram_bot import _format_bytes
        assert _format_bytes(500) == "500 B"
        assert _format_bytes(2048) == "2.0 KB"
        assert _format_bytes(1048576) == "1.0 MB"

    def test_session_keyboard(self):
        from ssh_watchdog.telegram_bot import _session_keyboard
        kb = _session_keyboard(42)
        buttons = kb.inline_keyboard[0]
        assert len(buttons) == 3
        assert "静默" in buttons[0].text
        assert "踢掉" in buttons[1].text
        assert "封禁" in buttons[2].text
        assert buttons[0].callback_data == "mute:42"
        assert buttons[1].callback_data == "kill:42"
        assert buttons[2].callback_data == "ban:42"
