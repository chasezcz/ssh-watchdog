# >>> ssh-watchdog
if [ -n "$SSH_CONNECTION" ] && [ -S /var/run/ssh-watchdog.sock ]; then
  __ssh_watchdog_preexec() {
    [ -n "$COMP_LINE" ] && return
    [ "$BASH_COMMAND" = "$PROMPT_COMMAND" ] && return
    /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook cmd \
      --connection "$SSH_CONNECTION" --pid $$ --cmd "$BASH_COMMAND" \
      </dev/null >/dev/null 2>&1 &
  }
  trap '__ssh_watchdog_preexec' DEBUG
fi
# <<< ssh-watchdog
