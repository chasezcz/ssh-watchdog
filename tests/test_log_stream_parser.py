import json
from pathlib import Path
from ssh_watchdog.log_stream import parse_log_line, LogEvent

FIXTURE = Path(__file__).parent / "fixtures" / "sshd_log_samples.ndjson"


def load_lines():
    with open(FIXTURE) as f:
        return [json.loads(line) for line in f if line.strip()]


class TestParseAccepted:
    def test_publickey(self):
        lines = load_lines()
        accepted = next(l for l in lines if "Accepted publickey" in l["eventMessage"])
        ev = parse_log_line(accepted)
        assert ev is not None
        assert ev.kind == "accepted"
        assert ev.user == "chase"
        assert ev.src_ip == "1.2.3.4"
        assert ev.src_port == 54231
        assert ev.sshd_pid == 12345

    def test_password(self):
        lines = load_lines()
        accepted = next(l for l in lines if "Accepted password" in l["eventMessage"])
        ev = parse_log_line(accepted)
        assert ev is not None
        assert ev.kind == "accepted"
        assert ev.user == "root"
        assert ev.src_ip == "5.6.7.8"


class TestParseOpened:
    def test_session_opened(self):
        lines = load_lines()
        opened = next(l for l in lines if "session opened for user" in l["eventMessage"])
        ev = parse_log_line(opened)
        assert ev is not None
        assert ev.kind == "opened"
        assert ev.user == "chase"
        assert ev.sshd_pid == 12345


class TestParseTransferred:
    def test_transferred(self):
        lines = load_lines()
        transferred = next(l for l in lines if "Transferred" in l["eventMessage"])
        ev = parse_log_line(transferred)
        assert ev is not None
        assert ev.kind == "transferred"
        assert ev.bytes_sent == 2048
        assert ev.bytes_received == 1024


class TestParseDisconnected:
    def test_disconnected(self):
        lines = load_lines()
        dc = next(l for l in lines if "Disconnected from" in l["eventMessage"])
        ev = parse_log_line(dc)
        assert ev is not None
        assert ev.kind == "disconnected"
        assert ev.src_ip == "1.2.3.4"
        assert ev.src_port == 54231

    def test_connection_closed(self):
        lines = load_lines()
        cc = next(l for l in lines if "Connection closed" in l["eventMessage"])
        ev = parse_log_line(cc)
        assert ev is not None
        assert ev.kind == "disconnected"
        assert ev.src_ip == "5.6.7.8"


class TestParseUnknown:
    def test_unknown_message_returns_none(self):
        lines = load_lines()
        unknown = next(l for l in lines if "random sshd internal" in l["eventMessage"])
        ev = parse_log_line(unknown)
        assert ev is None
