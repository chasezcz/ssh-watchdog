from __future__ import annotations

import asyncio
import grp
import json
import logging
import os
from typing import Awaitable, Callable, Optional

from ssh_watchdog.ipc import DecodeError, decode_frame

logger = logging.getLogger(__name__)

Handler = Callable[[dict], Awaitable[Optional[dict]]]


async def create_unix_server(
    socket_path: str, handler: Handler, *, mode: int = 0o660
) -> asyncio.AbstractServer:
    if os.path.exists(socket_path):
        os.unlink(socket_path)

    server = await asyncio.start_unix_server(
        lambda r, w: _handle_client(r, w, handler),
        path=socket_path,
    )
    os.chmod(socket_path, mode)
    if os.geteuid() == 0:
        try:
            staff_gid = grp.getgrnam("staff").gr_gid
            os.chown(socket_path, 0, staff_gid)
        except KeyError:
            logger.warning("staff 组不存在，跳过 chown")
    logger.info("Unix socket 监听在 %s (mode=%o)", socket_path, mode)
    return server


async def _handle_client(reader, writer, handler):
    try:
        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=300)
            if not line:
                break
            try:
                frame = decode_frame(line)
            except DecodeError as exc:
                logger.warning("帧解码失败: %s", exc)
                continue
            try:
                response = await handler(frame)
            except Exception:
                logger.exception("handler 内部异常")
                response = {"ok": False, "error": "内部错误"}

            if response is not None:
                writer.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
                await writer.drain()
    except asyncio.TimeoutError:
        pass
    except ConnectionResetError:
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def shutdown_server(server: asyncio.AbstractServer) -> None:
    server.close()
    try:
        await asyncio.wait_for(server.wait_closed(), timeout=5)
    except asyncio.TimeoutError:
        logger.warning("socket server 关闭超时")
