"""argparse-based CLI entry point for ssh-watchdog."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys

SOCKET_PATH = "/var/run/ssh-watchdog.sock"
SEND_TIMEOUT = 5.0


def _send_admin_frame(kind: str, **kwargs) -> dict:
    """Send an admin frame to the daemon and wait for the response."""
    payload = {"kind": kind, **kwargs}
    line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(SEND_TIMEOUT)
        sock.connect(SOCKET_PATH)
        sock.sendall(line)
        sock.shutdown(socket.SHUT_WR)
        buf = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        sock.close()
        return json.loads(buf.decode("utf-8"))
    except FileNotFoundError:
        print("Error: daemon is not running (socket not found)", file=sys.stderr)
        print("Hint: sudo launchctl kickstart system/dev.chase.ssh-watchdog", file=sys.stderr)
        sys.exit(1)
    except (ConnectionRefusedError, OSError) as exc:
        print(f"Error: cannot connect to daemon: {exc}", file=sys.stderr)
        sys.exit(1)


def _print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_ban(args):
    _send_admin_frame("admin.ban", ip=args.ip, reason=args.reason or "", by="cli")
    print(f"已封禁 {args.ip}")


def cmd_unban(args):
    _send_admin_frame("admin.unban", ip=args.ip)
    print(f"已解封 {args.ip}")


def cmd_bans(args):
    resp = _send_admin_frame("admin.bans")
    if resp.get("ok"):
        bans = resp.get("data", [])
        if not bans:
            print("当前没有封禁的 IP。")
            return
        for b in bans:
            print(f"  {b['ip']}  —  {b['reason'] or '无备注'}  —  {b['banned_at']}")
    else:
        print(f"错误: {resp.get('error')}")


def cmd_sessions(args):
    resp = _send_admin_frame("admin.sessions")
    if resp.get("ok"):
        sessions = resp.get("data", [])
        if not sessions:
            print("当前没有活跃的 SSH 会话。")
            return
        for s in sessions:
            status = "🟢" if s.get("closed_at") is None else "🔴"
            print(
                f"  {status} #{s['id']}  {s['user']} @ {s['tty']}  "
                f"来自 {s['src_ip']}:{s['src_port']}  "
                f"打开于 {s['opened_at']}  "
                f"↑{s['bytes_out']}B ↓{s['bytes_in']}B"
            )
    else:
        print(f"错误: {resp.get('error')}")


def cmd_history(args):
    import re
    m = re.match(r"(\d+)\s*(h|hour|hours|d|day|days)?", args.since or "24h")
    hours = 24
    if m:
        val = int(m.group(1))
        unit = m.group(2) or "h"
        if unit.startswith("d"):
            hours = val * 24
        else:
            hours = val
    secs = hours * 3600
    resp = _send_admin_frame("admin.history", since_seconds=secs)
    if resp.get("ok"):
        sessions = resp.get("data", [])
        if not sessions:
            print(f"过去 {hours} 小时没有 SSH 会话记录。")
            return
        for s in sessions:
            status = "🟢" if s.get("closed_at") is None else "🔴"
            print(
                f"  {status} #{s['id']}  {s['user']}  "
                f"{s['src_ip']}:{s['src_port']}  "
                f"{s['cmd_count']} 条命令  "
                f"{s['opened_at']}"
            )
    else:
        print(f"错误: {resp.get('error')}")


def cmd_show(args):
    resp = _send_admin_frame("admin.show", session_id=args.session_id)
    if resp.get("ok"):
        s = resp.get("data", {})
        print(f"会话 #{s['id']}")
        print(f"  用户: {s['user']}")
        print(f"  来源: {s['src_ip']}:{s['src_port']}")
        print(f"  TTY:  {s.get('tty', '-')}")
        print(f"  打开: {s['opened_at']}")
        print(f"  关闭: {s.get('closed_at', '进行中')}")
        print(f"  流量: ↑{s['bytes_out']}B ↓{s['bytes_in']}B  ({s.get('bytes_source', '-')})")
        print(f"  命令:")
        for c in s.get("commands", []):
            print(f"    {c['ran_at']}  {c['cmd']}")
    else:
        print(f"错误: {resp.get('error')}")


def cmd_mute(args):
    _send_admin_frame("admin.mute", session_id=args.session_id)
    print(f"已静默会话 {args.session_id}")


def cmd_unmute(args):
    _send_admin_frame("admin.unmute", session_id=args.session_id)
    print(f"已取消静默会话 {args.session_id}")


def cmd_stop_ssh(args):
    resp = _send_admin_frame("admin.stop_ssh")
    print(resp.get("data", resp.get("error", "")))


def cmd_start_ssh(args):
    resp = _send_admin_frame("admin.start_ssh")
    print(resp.get("data", resp.get("error", "")))


def cmd_status(args):
    resp = _send_admin_frame("admin.status")
    if resp.get("ok"):
        d = resp.get("data", {})
        print(f"守护进程: 运行中 (socket: {SOCKET_PATH})")
        print(f"活跃会话: {d.get('active_sessions', 0)}")
        print(f"封禁 IP:  {d.get('total_bans', 0)}")
    else:
        print(f"错误: {resp.get('error')}")


def cmd_hook(args):
    """hook subcommand: fire-and-forget, no response expected."""
    from ssh_watchdog.hooks import hook_sshrc, hook_cmd
    if args.hook_type == "sshrc":
        hook_sshrc(user=args.user, connection=args.connection, tty=args.tty)
    elif args.hook_type == "cmd":
        hook_cmd(connection=args.connection, pid=args.pid, cmd=args.cmd)


def cmd_daemon(args):
    """Start the daemon process."""
    from ssh_watchdog.daemon import main as daemon_main
    daemon_main()


def cmd_install(args):
    """Interactive install."""
    from ssh_watchdog.installer import install
    install(source_dir=args.source_dir)


def cmd_uninstall(args):
    """Uninstall ssh-watchdog."""
    from ssh_watchdog.installer import uninstall
    uninstall()


def main():
    parser = argparse.ArgumentParser(prog="ssh-watchdog", description="SSH monitoring & Telegram notifications")
    sub = parser.add_subparsers(dest="command")

    # daemon
    sub.add_parser("daemon", help="Start the daemon process").set_defaults(func=cmd_daemon)

    # hook
    hook_p = sub.add_parser("hook", help="Shell hook (called by sshrc/zshrc)")
    hook_sub = hook_p.add_subparsers(dest="hook_type")
    sshrc_p = hook_sub.add_parser("sshrc")
    # --ppid kept for backward compat with stale /etc/ssh/sshrc but ignored;
    # hook_sshrc now resolves the sshd-session PID from --tty itself.
    sshrc_p.add_argument("--ppid", type=int, required=False)
    sshrc_p.add_argument("--user", required=True)
    sshrc_p.add_argument("--connection", required=True)
    sshrc_p.add_argument("--tty", required=True)
    sshrc_p.set_defaults(func=cmd_hook)
    cmd_p = hook_sub.add_parser("cmd")
    cmd_p.add_argument("--connection", required=True)
    cmd_p.add_argument("--pid", type=int, required=True)
    cmd_p.add_argument("--cmd", required=True)
    cmd_p.set_defaults(func=cmd_hook)

    # install / uninstall
    install_parser = sub.add_parser("install", help="安装 ssh-watchdog（需要 sudo）")
    install_parser.add_argument("--source-dir", default=None, help="源码目录（默认当前目录）")
    install_parser.set_defaults(func=cmd_install)
    sub.add_parser("uninstall", help="卸载 ssh-watchdog（需要 sudo）").set_defaults(func=cmd_uninstall)

    # ban / unban / bans
    ban_p = sub.add_parser("ban", help="Ban an IP address")
    ban_p.add_argument("ip")
    ban_p.add_argument("--reason")
    ban_p.set_defaults(func=cmd_ban)

    unban_p = sub.add_parser("unban", help="Unban an IP address")
    unban_p.add_argument("ip")
    unban_p.set_defaults(func=cmd_unban)

    sub.add_parser("bans", help="List all banned IPs").set_defaults(func=cmd_bans)

    # sessions / history / show
    sub.add_parser("sessions", help="List active SSH sessions").set_defaults(func=cmd_sessions)

    hist_p = sub.add_parser("history", help="Show session history")
    hist_p.add_argument("--since", default="24h")
    hist_p.set_defaults(func=cmd_history)

    show_p = sub.add_parser("show", help="Show details for a session")
    show_p.add_argument("session_id", type=int)
    show_p.set_defaults(func=cmd_show)

    # mute / unmute
    mute_p = sub.add_parser("mute", help="Mute session notifications")
    mute_p.add_argument("session_id", type=int)
    mute_p.set_defaults(func=cmd_mute)

    unmute_p = sub.add_parser("unmute", help="Unmute session notifications")
    unmute_p.add_argument("session_id", type=int)
    unmute_p.set_defaults(func=cmd_unmute)

    # stop-ssh / start-ssh / status
    sub.add_parser("stop-ssh", help="Stop the SSH daemon").set_defaults(func=cmd_stop_ssh)
    sub.add_parser("start-ssh", help="Start the SSH daemon").set_defaults(func=cmd_start_ssh)
    sub.add_parser("status", help="Show daemon status").set_defaults(func=cmd_status)

    args = parser.parse_args()
    if not hasattr(args, "func"):
        parser.print_help()
        sys.exit(1)
    args.func(args)


if __name__ == "__main__":
    main()
