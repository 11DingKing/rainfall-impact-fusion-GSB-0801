"""时间处理工具。

统一约束：
* 对外接口全部使用带时区的 RFC 3339 字符串。
* 服务内部一律换算为 UTC（``tzinfo == timezone.utc``）。
* **严禁**使用无时区（naive）datetime——任何 naive 输入都会被拒绝。
"""

from __future__ import annotations

from datetime import datetime, timezone


class NaiveDatetimeError(ValueError):
    """当遇到缺少时区信息的 datetime 时抛出。"""


def ensure_aware(value: datetime) -> datetime:
    """校验 datetime 带时区，并归一化到 UTC。

    naive datetime 直接拒绝，不做“假定本地时区”这类隐式补偿。
    """
    if not isinstance(value, datetime):  # pragma: no cover - 防御性
        raise TypeError(f"expected datetime, got {type(value)!r}")
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise NaiveDatetimeError(
            "禁止使用无时区 datetime；请提供带时区的 RFC 3339 时间戳"
        )
    return value.astimezone(timezone.utc)


def parse_rfc3339(text: str) -> datetime:
    """解析 RFC 3339 字符串为 UTC-aware datetime。

    接受尾部 ``Z``（等价于 ``+00:00``）。拒绝不含时区偏移的字符串。
    """
    if not isinstance(text, str):  # pragma: no cover - 防御性
        raise TypeError(f"expected str, got {type(text)!r}")
    raw = text.strip()
    normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"非法的 RFC 3339 时间戳: {text!r}") from exc
    return ensure_aware(parsed)


def to_rfc3339(value: datetime) -> str:
    """把 UTC-aware datetime 序列化为带 ``Z`` 的 RFC 3339 字符串。"""
    utc = ensure_aware(value)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def utc_now() -> datetime:
    """当前 UTC-aware 时间。"""
    return datetime.now(timezone.utc)
