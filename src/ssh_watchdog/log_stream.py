from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass
class LogEvent:
    kind: str  # "accepted" | "opened" | "transferred" | "disconnected"
    user: str = ""
    src_ip: str = ""
    src_port: int = 0
    sshd_pid: int = 0
    bytes_sent: int = 0
    bytes_received: int = 0


# Parsing regexes (per spec section 4.4)
_RE_ACCEPTED = re.compile(
    r"Accepted\s+(?:publickey|password|keyboard-interactive)\s+for\s+(\S+)\s+from\s+(\S+)\s+port\s+(\d+)"
)
_RE_OPENED = re.compile(
    r"session opened for user\s+(\S+)"
)
_RE_TRANSFERRED = re.compile(
    r"Transferred:\s+sent\s+(\d+),\s+received\s+(\d+)\s+bytes"
)
# Only match session-level disconnect (child sshd): "Disconnected from user X IP port N"
# "Disconnected from IP port N" (without "user") is parent sshd exiting — ignore it
_RE_DISCONNECTED = re.compile(
    r"Disconnected from user \S+ (\S+)\s+port\s+(\d+)"
)
# "session closed for user X" — alternative disconnect signal
_RE_SESSION_CLOSED = re.compile(
    r"session closed for user\s+(\S+)"
)


def parse_log_line(entry: dict) -> LogEvent | None:
    """Parse a single log stream NDJSON entry, returning LogEvent or None."""
    msg = entry.get("eventMessage", "")
    pid = entry.get("processID", 0)

    # Accepted (publickey / password / keyboard-interactive)
    m = _RE_ACCEPTED.search(msg)
    if m:
        return LogEvent(
            kind="accepted",
            user=m.group(1),
            src_ip=m.group(2),
            src_port=int(m.group(3)),
            sshd_pid=pid,
        )

    # Session opened
    m = _RE_OPENED.search(msg)
    if m:
        return LogEvent(kind="opened", user=m.group(1), sshd_pid=pid)

    # Transferred
    m = _RE_TRANSFERRED.search(msg)
    if m:
        return LogEvent(
            kind="transferred",
            bytes_sent=int(m.group(1)),
            bytes_received=int(m.group(2)),
            sshd_pid=pid,
        )

    # Disconnected (session-level, not preauth)
    m = _RE_DISCONNECTED.search(msg)
    if m:
        return LogEvent(
            kind="disconnected",
            src_ip=m.group(1),
            src_port=int(m.group(2)),
        )

    # Session closed for user
    m = _RE_SESSION_CLOSED.search(msg)
    if m:
        return LogEvent(kind="session_closed", user=m.group(1), sshd_pid=pid)

    return None


async def subscribe_log_stream(callback) -> asyncio.Task:
    """Subscribe to log stream, parse entries, and invoke callback(log_event).

    Runs `log stream --predicate 'process == "sshd"' --style ndjson` as an
    async subprocess.  Returns an asyncio.Task that loops forever (with
    automatic restart on exit).
    """

    async def _run():
        while True:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "log", "stream",
                    "--predicate", "process == 'sshd'",
                    "--style", "ndjson",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                logger.info("log stream started")
                while True:
                    line = await proc.stdout.readline()
                    if not line:
                        break
                    try:
                        entry = json.loads(line)
                        ev = parse_log_line(entry)
                        if ev is not None:
                            await callback(ev)
                    except Exception:
                        pass  # skip unparseable lines
                await proc.wait()
                logger.warning("log stream process exited, retrying in 5s")
            except Exception:
                logger.exception("log stream exception, retrying in 5s")
            await asyncio.sleep(5)

    return asyncio.create_task(_run())
