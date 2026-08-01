"""Keyset cursor 分页：cursor 绑定筛选条件指纹。

- cursor 是不透明 token：base64url(JSON{v, t, f, k})。
- f = 筛选条件指纹（规范化后的查询参数 sha256 截断）：换一组筛选条件继续使用旧
  cursor 会被拒绝（CURSOR_FILTER_MISMATCH），防止跨条件串页。
- k = keyset 键（排序键的最后一个已见值）：翻页中途插入/重算发生在键之前的数据
  不会重发（不重复），键之后的数据按序到达（不漏）。
"""
from __future__ import annotations

import base64
import hashlib
import json

CURSOR_INVALID = "CURSOR_INVALID"
CURSOR_FILTER_MISMATCH = "CURSOR_FILTER_MISMATCH"


class CursorError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def fingerprint(params: dict) -> str:
    canon = json.dumps(params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def encode_cursor(kind: str, params: dict, key: list[str]) -> str:
    payload = {"v": 1, "t": kind, "f": fingerprint(params), "k": key}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(kind: str, params: dict, cursor: str, key_len: int) -> list[str]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        if payload.get("v") != 1 or payload.get("t") != kind:
            raise ValueError
        key = payload["k"]
        if not isinstance(key, list) or len(key) != key_len:
            raise ValueError
    except Exception as exc:
        raise CursorError(CURSOR_INVALID, "cursor 无法解析或已损坏") from exc
    if payload.get("f") != fingerprint(params):
        raise CursorError(
            CURSOR_FILTER_MISMATCH,
            "cursor 是在另一组筛选条件下生成的，不能跨条件继续使用",
        )
    return key
