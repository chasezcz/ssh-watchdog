from __future__ import annotations

import asyncio
import logging
import signal

from ssh_watchdog.config import Config
from ssh_watchdog.db import init_db, SessionRepo
from ssh_watchdog.socket_server import create_unix_server, shutdown_server
from ssh_watchdog.router import EventRouter

logger = logging.getLogger(__name__)


async def run_daemon(config: Config) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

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
        if ev.kind == "accepted":
            # Only create a session if sshrc didn't already send session.open
            existing = await SR(db).find_by_ssh_conn(ev.src_ip, ev.src_port)
            if existing is None:
                await router.handle({
                    "kind": "session.open",
                    "ts": "",
                    "user": ev.user,
                    "ssh_conn": f"{ev.src_ip} {ev.src_port} 0.0.0.0 22",
                    "tty": "(non-interactive)",
                    "sshd_pid": ev.sshd_pid,
                })
        elif ev.kind == "transferred":
            # Update byte counts (final value)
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
            if existing:
                await router.handle({
                    "kind": "session.close",
                    "ts": "",
                    "ssh_conn": f"{ev.src_ip} {ev.src_port} 0.0.0.0 22",
                    "sshd_pid": existing["sshd_pid"],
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
        config = Config.from_file(config_path)
    except FileNotFoundError:
        config = Config.from_env()
    asyncio.run(run_daemon(config))
