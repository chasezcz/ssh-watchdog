#!/bin/sh
# >>> ssh-watchdog
exec /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook sshrc \
  --ppid "$PPID" --user "$USER" --connection "$SSH_CONNECTION" --tty "$SSH_TTY" \
  </dev/null >/dev/null 2>&1 &
# <<< ssh-watchdog
