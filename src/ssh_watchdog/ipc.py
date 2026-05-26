from __future__ import annotations

import json
from typing import Any


class DecodeError(Exception):
    """帧解码失败。"""


MAX_FRAME_BYTES = 8192


def encode_frame(kind: str, **kwargs: Any) -> bytes:
    """将 kind + 关键字参数编码为一字节的 NDJSON 行（以 \n 结尾）。"""
    payload = {"kind": kind, **kwargs}
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def decode_frame(line: bytes) -> dict[str, Any]:
    """将一字节的 NDJSON 行解码为 dict。出错时抛出 DecodeError。"""
    stripped = line.strip()
    if not stripped:
        raise DecodeError("收到空帧")
    if len(stripped) > MAX_FRAME_BYTES:
        raise DecodeError(f"帧过大 ({len(stripped)} > {MAX_FRAME_BYTES})")
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise DecodeError(f"无效 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise DecodeError("帧必须是 JSON 对象")
    if "kind" not in data:
        raise DecodeError("帧缺少 'kind' 字段")
    return data
