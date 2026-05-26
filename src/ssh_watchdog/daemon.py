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

    # Database
    db = await init_db(config.db_path)

    # ActionExecutor -- conditional import (actions.py comes in task 7)
    try:
        from ssh_watchdog.actions import ActionExecutor
        actions = ActionExecutor(db)
    except ImportError:
        logger.warning("actions 模块不可用，admin 操作将受限")
        actions = None

    # Telegram bot -- conditional import (telegram_bot.py comes in task 11)
    telegram = None
    try:
        from ssh_watchdog.telegram_bot import TelegramBot
        telegram = TelegramBot(config, db)
        await telegram.start()
    except ImportError:
        logger.warning("telegram_bot 模块不可用，Telegram 通知将禁用")
    except Exception:
        logger.exception("Telegram bot 启动失败，继续运行")

    # Router
    router = EventRouter(db, actions, telegram)

    # On startup: restore pf bans + clean up orphaned sessions
    if actions is not None:
        await actions.restore_bans_from_db()
    orphan_count = await SessionRepo(db).close_orphaned_sessions()
    if orphan_count:
        logger.info("清理了 %d 个孤儿会话", orphan_count)

    # Socket server
    server = await create_unix_server(config.socket_path, router.handle)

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
    if telegram is not None:
        try:
            await telegram.stop()
        except Exception:
            logger.exception("Telegram bot 关闭失败")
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
