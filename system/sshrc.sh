#!/bin/sh
exec /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook sshrc \
  --user "$USER" --connection "$SSH_CONNECTION" --tty "$SSH_TTY" \
  </dev/null >/dev/null 2>&1 &
