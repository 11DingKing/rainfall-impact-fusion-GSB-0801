"""Keyset（游标）分页。

相比 offset 分页，keyset 游标在翻页过程中即使有迟到记录插入、触发影响事件重算，
也不会重复或漏项，因为：

* **游标绑定筛选条件**：cursor 内编码了本次查询的 filter 指纹，换筛选条件会使旧
  cursor 失效（``invalid_cursor``），避免跨条件错位。
* **按不可变、单调的键翻页**：
  - 观测按 ``(received_at, occurred_at, observation_id)`` —— 这些值一旦写入不再改变，
    新插入的迟到记录只会落在其应处的键位，不会移动已翻过的项。
  - 影响事件按 ``event_key`` —— 稳定身份键，重算只会改变某 key 下的版本/内容，
    不会改变 key 本身的排序位置；以「每个 key 的当前 OPEN 版本」为页元素，
    保证 key 全集有序且稳定。
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from .errors import InvalidCursorError


def _filter_fingerprint(filters: dict[str, Any]) -> str:
    """筛选条件指纹：绑定到 cursor，条件变化即令旧 cursor 失效。"""
    blob = json.dumps(filters, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def encode_cursor(filters: dict[str, Any], key: list[str]) -> str:
    """把「筛选指纹 + 排序键值」编码为不透明 cursor。"""
    payload = {"f": _filter_fingerprint(filters), "k": key}
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str, filters: dict[str, Any]) -> list[str]:
    """解码 cursor，并校验其绑定的筛选条件与当前一致。返回排序键值列表。"""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
        fingerprint = payload["f"]
        key = payload["k"]
    except (ValueError, KeyError, TypeError) as exc:
        raise InvalidCursorError("cursor 无法解析") from exc

    if fingerprint != _filter_fingerprint(filters):
        raise InvalidCursorError("cursor 与当前筛选条件不匹配")
    if not isinstance(key, list):
        raise InvalidCursorError("cursor 键格式非法")
    return key
