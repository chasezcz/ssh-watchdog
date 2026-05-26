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
