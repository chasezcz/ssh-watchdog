"""Fire-and-forget hook subcommands for sshrc and shell DEBUG trap.

These functions send NDJSON event frames to the daemon over a Unix domain
socket.  All errors are silently swallowed so that a missing or crashed daemon
never interferes with normal shell usage.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from datetime import datetime, timezone


SOCKET_PATH = "/var/run/ssh-watchdog.sock"
SEND_TIMEOUT = 2.0  # seconds
PS_TIMEOUT = 2.0  # seconds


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


def find_sshd_pid(tty: str) -> int:
    """Locate the sshd-session process bound to ``tty``.

    sshd's ``do_rc_files`` runs sshrc via ``popen("$shell -c '/bin/sh sshrc'")``,
    so ``$PPID`` inside sshrc points at a transient ``sh -c`` / ``zsh -c``
    that dies the moment sshrc.sh exits — using it as a polling target makes
    the hook falsely report ``session.close`` ~2 seconds after every login.
    Instead, scan ``ps`` for the user-context sshd-session whose argv mentions
    this tty: that process lives for the whole session and dies on logout.
    Returns 0 if no candidate is found (caller should then skip polling).
    """
    if not tty:
        return 0
    tty_short = tty.replace("/dev/", "")
    try:
        out = subprocess.check_output(
            ["ps", "-axo", "pid,ucomm,args"],
            text=True,
            timeout=PS_TIMEOUT,
        )
    except Exception:
        return 0
    for line in out.splitlines():
        if "ssh-watchdog" in line:
            continue
        if "sshd" not in line:
            continue
        if tty_short and tty_short not in line:
            continue
        parts = line.strip().split(None, 2)
        if parts and parts[0].isdigit():
            return int(parts[0])
    return 0


def hook_sshrc(user: str, connection: str, tty: str) -> None:
    """sshrc hook: send ``session.open``, then poll the sshd-session process
    bound to ``tty`` and send ``session.close`` once it disappears.

    Runs backgrounded from ``/etc/ssh/sshrc`` so it never blocks login.
    """
    sshd_pid = find_sshd_pid(tty)
    send_frame_to_daemon(
        "session.open",
        user=user,
        ssh_conn=connection,
        tty=tty,
        sshd_pid=sshd_pid,
    )
    if sshd_pid <= 0:
        # No reliable polling target — daemon's log_stream subscription will
        # observe the eventual "Disconnected from user" line and close the
        # session itself. Bailing out here is far safer than polling a PID
        # that might already be dead or reused.
        return
    while True:
        time.sleep(2)
        try:
            os.kill(sshd_pid, 0)
        except OSError:
            send_frame_to_daemon(
                "session.close",
                ssh_conn=connection,
                sshd_pid=sshd_pid,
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
