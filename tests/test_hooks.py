"""Unit tests for hooks.find_sshd_pid and hook_sshrc polling target.

Reproduces the bug where sshrc.sh's $PPID points to a transient
sh -c / zsh -c process from sshd's popen() chain, which dies right
after sshrc.sh exits, causing hook_sshrc to falsely report close.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from ssh_watchdog import hooks


# Sample `ps -axo pid,ucomm,args` output captured during a real
# `ssh localhost` session (macOS 26, Apple OpenSSH "sshd-session").
PS_OUTPUT_TYPICAL = """  PID UCOMM           ARGS
67701 sshd-session    sshd-session: chase [priv]
67709 sshd-session    sshd-session: chase@ttys004
67712 Python          /opt/ssh-watchdog/.venv/bin/python /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook sshrc --user chase --connection 127.0.0.1 64931 127.0.0.1 22 --tty /dev/ttys004
"""

# Variation: stock OpenSSH (not Apple's sshd-session split).
PS_OUTPUT_STOCK_SSHD = """  PID UCOMM   ARGS
12000 sshd    sshd: chase [priv]
12005 sshd    sshd: chase@pts/3
12010 ssh-watchdog ssh-watchdog hook sshrc --tty /dev/pts/3
"""

# No matching sshd: only the watchdog itself (degenerate; should give 0).
PS_OUTPUT_NO_MATCH = """  PID UCOMM   ARGS
12010 Python  /opt/ssh-watchdog/.venv/bin/python ssh-watchdog hook sshrc --tty /dev/ttys004
"""


def _mock_ps(output: str):
    """Return a context manager that mocks subprocess.check_output for ps."""
    return patch.object(hooks.subprocess, "check_output", return_value=output)


def test_find_sshd_pid_apple_sshd_session():
    """Apple sshd-session: locate the user-context entry by tty."""
    with _mock_ps(PS_OUTPUT_TYPICAL):
        assert hooks.find_sshd_pid("/dev/ttys004") == 67709


def test_find_sshd_pid_stock_openssh():
    """Stock OpenSSH labels processes 'sshd: user@pts/N'."""
    with _mock_ps(PS_OUTPUT_STOCK_SSHD):
        assert hooks.find_sshd_pid("/dev/pts/3") == 12005


def test_find_sshd_pid_skips_watchdog_self():
    """Must not return the watchdog's own pid even though tty matches."""
    with _mock_ps(PS_OUTPUT_TYPICAL):
        # Verifies the 'ssh-watchdog' line containing /dev/ttys004 is skipped.
        result = hooks.find_sshd_pid("/dev/ttys004")
        assert result != 67712


def test_find_sshd_pid_no_match_returns_zero():
    with _mock_ps(PS_OUTPUT_NO_MATCH):
        assert hooks.find_sshd_pid("/dev/ttys004") == 0


def test_find_sshd_pid_empty_tty_returns_zero():
    # Don't even invoke ps if tty is empty.
    assert hooks.find_sshd_pid("") == 0


def test_find_sshd_pid_ps_failure_returns_zero():
    with patch.object(hooks.subprocess, "check_output", side_effect=OSError("boom")):
        assert hooks.find_sshd_pid("/dev/ttys004") == 0


def test_hook_sshrc_no_sshd_pid_skips_polling():
    """When find_sshd_pid returns 0 (no sshd ancestor located), the hook must
    send session.open then return immediately — never enter the kill() loop —
    so a missing PID never causes a false session.close.
    """
    sent = []

    def fake_send(kind, **kwargs):
        sent.append((kind, kwargs))

    with patch.object(hooks, "send_frame_to_daemon", side_effect=fake_send), \
         patch.object(hooks, "find_sshd_pid", return_value=0), \
         patch.object(hooks.time, "sleep") as sleep_mock, \
         patch.object(hooks.os, "kill") as kill_mock:
        hooks.hook_sshrc(user="chase", connection="1.2.3.4 5 6.7.8.9 22",
                         tty="/dev/ttys004")

    kinds = [k for k, _ in sent]
    assert kinds == ["session.open"], f"expected only session.open, got {kinds}"
    sleep_mock.assert_not_called()
    kill_mock.assert_not_called()


def test_hook_sshrc_polls_resolved_sshd_pid():
    """When find_sshd_pid resolves a real PID, the hook polls THAT pid (not
    the legacy $PPID) and only sends close once kill(pid, 0) errors out.
    """
    sent = []

    def fake_send(kind, **kwargs):
        sent.append((kind, kwargs))

    poll_calls = []

    def fake_kill(pid, sig):
        poll_calls.append((pid, sig))
        if len(poll_calls) >= 3:
            raise ProcessLookupError()

    with patch.object(hooks, "send_frame_to_daemon", side_effect=fake_send), \
         patch.object(hooks, "find_sshd_pid", return_value=67709), \
         patch.object(hooks.time, "sleep"), \
         patch.object(hooks.os, "kill", side_effect=fake_kill):
        hooks.hook_sshrc(user="chase",
                         connection="127.0.0.1 64931 127.0.0.1 22",
                         tty="/dev/ttys004")

    # Polled the resolved sshd PID, not anything else.
    assert all(pid == 67709 for pid, _ in poll_calls)
    # Open then close, in order.
    assert [k for k, _ in sent] == ["session.open", "session.close"]
    # The close frame carries the resolved sshd_pid.
    assert sent[1][1].get("sshd_pid") == 67709
