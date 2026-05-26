# >>> ssh-watchdog
if [[ -n $SSH_CONNECTION && -S /var/run/ssh-watchdog.sock ]]; then
  __ssh_watchdog_preexec() {
    /opt/ssh-watchdog/.venv/bin/ssh-watchdog hook cmd \
      --connection "$SSH_CONNECTION" --pid $$ --cmd "$1" \
      </dev/null >/dev/null 2>&1 &!
  }
  preexec_functions+=(__ssh_watchdog_preexec)
fi
# <<< ssh-watchdog
