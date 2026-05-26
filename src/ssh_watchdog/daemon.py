from __future__ import annotations

import asyncio
import logging
import signal
from pathlib import Path

from ssh_watchdog.config import Config
from ssh_watchdog.db import init_db, SessionRepo
from ssh_watchdog.socket_server import create_unix_server, shutdown_server
from ssh_watchdog.router import EventRouter

logger = logging.getLogger(__name__)


async def run_daemon(config: Config) -> None:
    log_handler = logging.FileHandler(config.log_path)
    log_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logging.root.addHandler(log_handler)
    logging.root.setLevel(logging.INFO)

    db = await init_db(config.db_path)

    from ssh_watchdog.actions import ActionExecutor
    actions = ActionExecutor(db)

    # Startup: restore pf bans + clean up orphaned sessions
    await actions.restore_bans_from_db()
    orphan_count = await SessionRepo(db).close_orphaned_sessions()
    if orphan_count:
        logger.info("清理了 %d 个孤儿会话", orphan_count)

    # Start Telegram bot
    from ssh_watchdog.telegram_bot import TelegramBot
    telegram = TelegramBot(config, db)
    await telegram.start()

    # Router
    router = EventRouter(db, actions, telegram)

    # Socket server
    server = await create_unix_server(config.socket_path, router.handle)

    # Start log stream (feeds fallback events into the router)
    from ssh_watchdog.log_stream import subscribe_log_stream

    async def _on_log_event(ev):
        from ssh_watchdog.db import SessionRepo as SR
        logger.info("log event: kind=%s user=%s src=%s:%s pid=%s", ev.kind, ev.user, ev.src_ip, ev.src_port, ev.sshd_pid)
        if ev.kind == "accepted":
            existing = await SR(db).find_by_ssh_conn(ev.src_ip, ev.src_port)
            logger.info("accepted: existing=%s", existing is not None)
            if existing is None:
                pass  # sshrc hook handles session creation; don't create from log stream
        elif ev.kind == "transferred":
            active = await SR(db).get_active_sessions()
            for s in active:
                if s["sshd_pid"] == ev.sshd_pid:
                    await SR(db).update_bytes(
                        s["id"],
                        bytes_in=ev.bytes_received,
                        bytes_out=ev.bytes_sent,
                        source="sshd_verbose",
                    )
        elif ev.kind == "disconnected":
            existing = await SR(db).find_by_ssh_conn(ev.src_ip, ev.src_port)
            logger.info("disconnected: src=%s:%s existing=%s", ev.src_ip, ev.src_port, existing is not None)
            if existing:
                await router.handle({
                    "kind": "session.close",
                    "ts": "",
                    "ssh_conn": f"{ev.src_ip} {ev.src_port} 0.0.0.0 22",
                    "sshd_pid": existing["sshd_pid"],
                })
        elif ev.kind == "session_closed":
            existing = await SR(db).find_by_sshd_pid(ev.sshd_pid)
            logger.info("session_closed: pid=%s existing=%s", ev.sshd_pid, existing is not None)
            if existing:
                await router.handle({
                    "kind": "session.close",
                    "ts": "",
                    "ssh_conn": f"{existing['src_ip']} {existing['src_port']} {existing['dst_ip']} {existing['dst_port']}",
                    "sshd_pid": ev.sshd_pid,
                })

    log_stream_task = await subscribe_log_stream(_on_log_event)

    # Start nettop sampler
    from ssh_watchdog.nettop import nettop_loop
    nettop_task = asyncio.create_task(nettop_loop(db))

    # Graceful shutdown
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _on_signal():
        logger.info("收到终止信号，正在关闭...")
        stop_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _on_signal)

    await stop_event.wait()

    # Shutdown
    log_stream_task.cancel()
    nettop_task.cancel()
    await telegram.stop()
    await shutdown_server(server)
    await db.close()
    logger.info("守护进程已退出")


def main() -> None:
    config_path = "/etc/ssh-watchdog/config.toml"
    try:
        config = Config.from_file(Path(config_path))
    except FileNotFoundError:
        config = Config.from_env()
    asyncio.run(run_daemon(config))
