"""Fire-and-forget hook subcommands for sshrc and shell DEBUG trap.

These functions send NDJSON event frames to the daemon over a Unix domain
socket.  All errors are silently swallowed so that a missing or crashed daemon
never interferes with normal shell usage.
"""
from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime, timezone


SOCKET_PATH = "/var/run/ssh-watchdog.sock"
SEND_TIMEOUT = 2.0  # seconds


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def send_frame_to_daemon(kind: str, **kwargs) -> None:
    """Send a single NDJSON frame to the daemon.

    All exceptions are silently caught -- if the daemon is not running the
    calling shell session must not be affected.
    """
    payload = {"kind": kind, "ts": _now(), **kwargs}
    line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(SEND_TIMEOUT)
        sock.connect(SOCKET_PATH)
        sock.sendall(line)
        sock.close()
    except Exception:
        pass  # daemon not running -- never break the shell


def hook_sshrc(ppid: int, user: str, connection: str, tty: str) -> None:
    """sshrc hook: send ``session.open``, then wait for the parent sshd to exit
    and send ``session.close``.

    This function is intended to be backgrounded (``&``) from ``/etc/ssh/sshrc``
    so it does not block the user's login.
    """
    send_frame_to_daemon(
        "session.open",
        user=user,
        ssh_conn=connection,
        tty=tty,
        sshd_pid=ppid,
    )
    # Poll until the parent sshd process exits, then notify close.
    while True:
        time.sleep(2)
        try:
            os.kill(ppid, 0)
        except OSError:
            send_frame_to_daemon(
                "session.close",
                ssh_conn=connection,
                sshd_pid=ppid,
            )
            break


def hook_cmd(connection: str, pid: int, cmd: str) -> None:
    """preexec / DEBUG-trap hook: fire a single ``cmd`` frame.

    Must return as fast as possible so it does not perceptibly slow down the
    user's interactive shell.
    """
    send_frame_to_daemon(
        "cmd",
        ssh_conn=connection,
        shell_pid=pid,
        cmd=cmd,
    )
