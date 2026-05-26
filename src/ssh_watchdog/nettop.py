from __future__ import annotations

import asyncio
import logging
import re
import subprocess

import aiosqlite

from ssh_watchdog.db import SessionRepo

logger = logging.getLogger(__name__)


def sample_bytes(pids: list[int]) -> dict[int, tuple[int, int]]:
    """对给定 PID 列表采样一次 nettop，返回 {pid: (bytes_in, bytes_out)}。
    无法采样的 PID 不出现在结果中。"""
    if not pids:
        return {}

    args = ["nettop", "-P", "-L", "1", "-x", "-J", "bytes_in,bytes_out"]
    for pid in pids:
        args.extend(["-p", str(pid)])

    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=15
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        logger.warning("nettop 执行失败: %s", exc)
        return {}

    output = {}
    for line in result.stdout.splitlines():
        parts = line.strip().split(",")
        if len(parts) >= 3:
            try:
                pid = int(parts[0].strip().split(".")[0])
                bytes_in = int(parts[1].strip())
                bytes_out = int(parts[2].strip())
                output[pid] = (bytes_in, bytes_out)
            except (ValueError, IndexError):
                continue
    return output


async def nettop_loop(db: aiosqlite.Connection, interval: float = 30.0) -> None:
    """每 interval 秒采样一次活跃会话的流量。作为 asyncio Task 运行。"""
    sessions = SessionRepo(db)
    while True:
        try:
            active = await sessions.get_active_sessions()
            pids = [s["sshd_pid"] for s in active if s["sshd_pid"] > 0]
            if pids:
                samples = sample_bytes(pids)
                for sess in active:
                    pid = sess["sshd_pid"]
                    if pid in samples:
                        bi, bo = samples[pid]
                        await sessions.update_bytes(
                            sess["id"], bytes_in=bi, bytes_out=bo, source="nettop"
                        )
        except Exception:
            logger.exception("nettop 采样循环异常")
        await asyncio.sleep(interval)
