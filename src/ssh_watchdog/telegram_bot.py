# src/ssh_watchdog/telegram_bot.py
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import aiosqlite
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from ssh_watchdog.config import Config
from ssh_watchdog.db import SessionRepo, CommandRepo, BanRepo
from ssh_watchdog.actions import ActionExecutor

logger = logging.getLogger(__name__)

BATCH_INTERVAL = 1.5  # 秒
MAX_MESSAGE_LENGTH = 4000


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _format_duration(seconds: int) -> str:
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def _format_bytes(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def _session_keyboard(session_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("\U0001f507 静默", callback_data=f"mute:{session_id}"),
            InlineKeyboardButton("⛔ 踢掉", callback_data=f"kill:{session_id}"),
            InlineKeyboardButton("\U0001f6ab 封禁+踢", callback_data=f"ban:{session_id}"),
        ]
    ])


class TelegramBot:
    def __init__(self, config: Config, db: aiosqlite.Connection):
        self.config = config
        self.db = db
        self.sessions = SessionRepo(db)
        self.commands = CommandRepo(db)
        self.bans = BanRepo(db)
        self.actions = ActionExecutor(db)
        self._app: Application | None = None
        self._pending_edits: dict[int, list[tuple[str, str]]] = {}  # session_id -> [(cmd, ran_at)]
        self._batch_task: asyncio.Task | None = None

    # -- lifecycle --

    async def start(self) -> None:
        self._app = (
            Application.builder()
            .token(self.config.bot_token)
            .build()
        )
        self._app.add_handler(CommandHandler("start", self._handle_start))
        self._app.add_handler(CommandHandler("help", self._handle_help))
        self._app.add_handler(CommandHandler("sessions", self._handle_sessions))
        self._app.add_handler(CommandHandler("bans", self._handle_bans))
        self._app.add_handler(CommandHandler("unban", self._handle_unban))
        self._app.add_handler(CommandHandler("stop_ssh", self._handle_stop_ssh))
        self._app.add_handler(CommandHandler("start_ssh", self._handle_start_ssh))
        self._app.add_handler(CommandHandler("status", self._handle_status))
        self._app.add_handler(CommandHandler("history", self._handle_history))
        self._app.add_handler(CallbackQueryHandler(self._handle_callback))
        await self._app.initialize()
        await self._app.start()
        await self._app.updater.start_polling(
            allowed_updates=["message", "callback_query"],
            timeout=30,
        )
        self._batch_task = asyncio.create_task(self._flush_loop())
        logger.info("Telegram bot 已启动")

    async def stop(self) -> None:
        if self._batch_task:
            self._batch_task.cancel()
        if self._app:
            await self._app.updater.stop()
            await self._app.stop()
            await self._app.shutdown()
        logger.info("Telegram bot 已停止")

    # -- push interfaces (called by router) --

    async def notify_session_open(self, *, session_id: int, user: str,
                                   src_ip: str, src_port: int, tty: str,
                                   opened_at: str) -> None:
        ts = opened_at.split("T")[1].split("+")[0].split("-")[0] if "T" in opened_at else _now()
        text = (
            f"\U0001f7e2 SSH 新会话\n"
            f"{user} @ {tty}\n"
            f"来源: {src_ip}:{src_port}\n"
            f"时间: {ts}"
        )
        for chat_id in self.config.allowed_chat_ids:
            try:
                msg = await self._app.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_markup=_session_keyboard(session_id),
                )
                await self.sessions.set_tg_message_id(
                    session_id, tg_chat_id=chat_id, tg_message_id=msg.message_id
                )
            except Exception:
                logger.exception("发送会话通知失败")

    async def notify_command(self, *, session_id: int, cmd: str, ran_at: str) -> None:
        ts = ran_at.split("T")[1].split("+")[0].split("-")[0] if "T" in ran_at else _now()
        if session_id not in self._pending_edits:
            self._pending_edits[session_id] = []
        self._pending_edits[session_id].append((cmd, ts))

    async def notify_session_close(self, *, session_id: int, close_reason: str) -> None:
        # flush remaining commands
        await self._flush_session(session_id, final=True)

        sess = await self.sessions.get_session(session_id)
        if sess is None:
            return

        icon = {"logout": "\U0001f534", "killed": "⚫️", "banned": "\U0001f6ab"}.get(close_reason, "\U0001f534")
        cmds = await self.commands.get_commands(session_id)
        dur = ""
        if sess["opened_at"] and sess.get("closed_at"):
            try:
                opened = datetime.fromisoformat(sess["opened_at"])
                closed = datetime.fromisoformat(sess["closed_at"])
                dur = _format_duration(int((closed - opened).total_seconds()))
            except ValueError:
                pass

        summary = (
            f"\n{icon} 已关闭 {_now()}"
            f" — {dur}"
            f" — {len(cmds)} 条命令"
            f" — ↑{_format_bytes(sess['bytes_out'])} ↓{_format_bytes(sess['bytes_in'])}"
        )
        if sess.get("tg_chat_id") and sess.get("tg_message_id"):
            try:
                msg = await self._app.bot.edit_message_text(
                    chat_id=sess["tg_chat_id"],
                    message_id=sess["tg_message_id"],
                    text=summary,
                )
            except Exception:
                logger.exception("编辑关闭通知失败")

    # -- batching logic --

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(BATCH_INTERVAL)
            sessions = list(self._pending_edits.keys())
            for sid in sessions:
                await self._flush_session(sid, final=False)

    async def _flush_session(self, session_id: int, *, final: bool) -> None:
        pending = self._pending_edits.pop(session_id, [])
        if not pending:
            return
        sess = await self.sessions.get_session(session_id)
        if sess is None:
            return
        if not sess.get("tg_chat_id") or not sess.get("tg_message_id"):
            return

        lines = []
        for cmd, ts in pending:
            lines.append(f"▸ {ts} {cmd}")

        try:
            chat_id = sess["tg_chat_id"]
            msg_id = sess["tg_message_id"]

            append_text = "\n".join(lines)
            if len(append_text) > MAX_MESSAGE_LENGTH:
                append_text = append_text[:MAX_MESSAGE_LENGTH - 50] + "\n… (已截断，请用 CLI show 查看完整记录)"

            new_msg = await self._app.bot.send_message(
                chat_id=chat_id,
                text=append_text,
                reply_to_message_id=msg_id,
            )
        except Exception:
            logger.exception("刷新命令批次失败")

    # -- auth --

    def _check_auth(self, update: Update) -> bool:
        chat_id = update.effective_chat.id if update.effective_chat else 0
        allowed = chat_id in self.config.allowed_chat_ids
        if not allowed:
            logger.warning("未授权的 chat_id: %s", chat_id)
        return allowed

    # -- Telegram command handlers --

    async def _handle_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        await update.message.reply_text("SSH Watchdog 正在运行。使用 /help 查看所有命令。")

    async def _handle_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        text = (
            "SSH Watchdog 命令：\n\n"
            "/status — 查看当前状态（活跃会话数、封禁数）\n"
            "/sessions — 列出当前 SSH 连接，可踢掉或封禁\n"
            "/bans — 查看封禁列表，可解封\n"
            "/unban <ip> — 解封指定 IP\n"
            "/history — 最近 24 小时会话记录\n"
            "/stop_ssh — 关闭 SSH 服务（所有连接断开）\n"
            "/start_ssh — 重新开启 SSH 服务\n"
            "/help — 显示此帮助\n\n"
            "SSH 登录通知自带按钮：\n"
            "🔇 静默 — 本次连接不再推送命令\n"
            "⛔ 踢掉 — 立即断开\n"
            "🚫 封禁+踢 — 断开并永久封禁 IP"
        )
        await update.message.reply_text(text)

    async def _handle_sessions(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        active = await self.sessions.get_active_sessions()
        if not active:
            await update.message.reply_text("当前没有活跃的 SSH 会话。")
            return
        for s in active:
            text = f"\U0001f7e2 {s['user']} @ {s['tty']} — {s['src_ip']}:{s['src_port']} — {s['opened_at']}"
            await update.message.reply_text(
                text,
                reply_markup=InlineKeyboardMarkup([
                    [
                        InlineKeyboardButton("⛔ 踢掉", callback_data=f"kill:{s['id']}"),
                        InlineKeyboardButton("\U0001f6ab 封禁+踢", callback_data=f"ban:{s['id']}"),
                    ]
                ]),
            )

    async def _handle_bans(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        bans = await self.bans.get_all_bans()
        if not bans:
            await update.message.reply_text("当前没有封禁的 IP。")
            return
        for b in bans:
            text = f"\U0001f6ab {b['ip']} — {b['reason'] or '无备注'} — {b['banned_at']}"
            await update.message.reply_text(
                text,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ 解封", callback_data=f"unban:{b['ip']}")],
                ]),
            )

    async def _handle_unban(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        args = (context.args or [])
        if not args:
            await update.message.reply_text("用法: /unban <ip>")
            return
        result = await self.actions.unban_ip(args[0])
        await update.message.reply_text(result.message)

    async def _handle_stop_ssh(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        await update.message.reply_text(
            "确定要关闭 SSH 服务吗？所有现有连接都会被踢掉。",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⚠️ 确认关闭", callback_data="stop:confirm")],
            ]),
        )

    async def _handle_start_ssh(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        result = await self.actions.start_ssh()
        await update.message.reply_text(result.message)

    async def _handle_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        active = await self.sessions.get_active_sessions()
        bans = await self.bans.get_all_bans()
        text = (
            f"SSH Watchdog 状态\n"
            f"活跃会话: {len(active)}\n"
            f"封禁 IP: {len(bans)}\n"
            f"守护进程: 运行中"
        )
        await update.message.reply_text(text)

    async def _handle_history(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            return
        args = (context.args or [])
        hours = int(args[0]) if args else 24
        sessions = await self.sessions.get_history(since_seconds=hours * 3600)
        if not sessions:
            await update.message.reply_text(f"过去 {hours} 小时没有 SSH 会话记录。")
            return
        lines = [f"过去 {hours} 小时的 SSH 会话:"]
        for s in sessions[:20]:
            status = "\U0001f7e2" if s["closed_at"] is None else "\U0001f534"
            lines.append(
                f"{status} {s['user']} — {s['src_ip']}:{s['src_port']} "
                f"— {s['cmd_count']} 条命令 — {s['opened_at']}"
            )
        await update.message.reply_text("\n".join(lines))

    async def _handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._check_auth(update):
            await update.callback_query.answer("未授权")
            return
        query = update.callback_query
        data = query.data

        try:
            if data.startswith("kill:"):
                sid = int(data.split(":")[1])
                result = await self.actions.kill_session(sid)
                await query.answer(result.message)
                await query.edit_message_text(f"⛔ {result.message}")

            elif data.startswith("ban:"):
                sid = int(data.split(":")[1])
                sess = await self.sessions.get_session(sid)
                if sess:
                    result = await self.actions.ban_ip(sess["src_ip"], reason="telegram", by="telegram")
                    await query.answer(result.message)
                    await query.edit_message_text(f"\U0001f6ab {result.message}")
                else:
                    await query.answer("会话不存在")

            elif data.startswith("mute:"):
                sid = int(data.split(":")[1])
                await self.sessions.set_muted(sid, True)
                await query.answer("已静默本次会话")
                await query.edit_message_text(query.message.text + "\n\n\U0001f507 已静默")

            elif data.startswith("unban:"):
                ip = data.split(":", 1)[1]
                result = await self.actions.unban_ip(ip)
                await query.answer(result.message)
                await query.edit_message_text(f"✅ {result.message}")

            elif data == "stop:confirm":
                result = await self.actions.stop_ssh()
                await query.answer(result.message)
                await query.edit_message_text(f"⚠️ {result.message}")

            else:
                await query.answer("未知操作")

        except Exception:
            logger.exception("处理 callback 失败: %s", data)
            await query.answer("操作失败")
