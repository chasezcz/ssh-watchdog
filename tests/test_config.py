import tempfile
import os
from pathlib import Path
from ssh_watchdog.config import Config, _load_dotenv


class TestLoadDotenv:
    def test_parses_basic_env(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text('TELEGRAM_BOT_API="123:abc"\nTELEGRAM_ALLOWED_CHAT_IDS=111,222\n')
        result = _load_dotenv(env)
        assert result["TELEGRAM_BOT_API"] == "123:abc"
        assert result["TELEGRAM_ALLOWED_CHAT_IDS"] == "111,222"

    def test_skips_comments_and_blanks(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("# comment\n\nFOO=bar\n")
        result = _load_dotenv(env)
        assert result == {"FOO": "bar"}

    def test_does_not_override_existing_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("FOO", "from_env")
        env = tmp_path / ".env"
        env.write_text("FOO=from_file\n")
        result = _load_dotenv(env)
        assert "FOO" not in result  # 环境变量优先

    def test_missing_file_returns_empty(self, tmp_path):
        result = _load_dotenv(tmp_path / "nonexistent.env")
        assert result == {}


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

        cfg = Config.from_env(dotenv_path=Path("/nonexistent/.env"))
        assert cfg.bot_token == "env_token"
        assert cfg.allowed_chat_ids == [111, 222, 333]
        assert cfg.socket_path == "/var/run/ssh-watchdog.sock"
        assert cfg.db_path == "/var/lib/ssh-watchdog/state.db"

    def test_reads_from_dotenv_file(self, monkeypatch, tmp_path):
        monkeypatch.delenv("TELEGRAM_BOT_API", raising=False)
        monkeypatch.delenv("TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
        env = tmp_path / ".env"
        env.write_text('TELEGRAM_BOT_API="dotenv_token"\nTELEGRAM_ALLOWED_CHAT_IDS=444,555\n')

        cfg = Config.from_env(dotenv_path=env)
        assert cfg.bot_token == "dotenv_token"
        assert cfg.allowed_chat_ids == [444, 555]

    def test_env_vars_take_precedence_over_dotenv(self, monkeypatch, tmp_path):
        monkeypatch.setenv("TELEGRAM_BOT_API", "env_wins")
        env = tmp_path / ".env"
        env.write_text('TELEGRAM_BOT_API="dotenv_loses"\n')

        cfg = Config.from_env(dotenv_path=env)
        assert cfg.bot_token == "env_wins"

    def test_missing_bot_token_raises(self, monkeypatch):
        import pytest
        monkeypatch.delenv("TELEGRAM_BOT_API", raising=False)
        monkeypatch.delenv("TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
        with pytest.raises(ValueError, match="TELEGRAM_BOT_API"):
            Config.from_env(dotenv_path=Path("/nonexistent/.env"))
