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
