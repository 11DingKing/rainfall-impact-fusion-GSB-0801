"""初始种子数据：python -m app.seed

五条证据（同一 region_code=330102，occurred_at 跨越 UTC 日界，聚为同一影响事件）：
1. 42.5 毫米已验证雨量
2. 值为 null、质量 missing 的雨量（缺测，与 0 严格区分）
3. 5.86 米临时（provisional）水位
4. 道路积水现场快报
5. 边坡关注记录（隐患点）

脚本幂等：重复执行全部记为 duplicate，不产生重复数据。
"""
from __future__ import annotations

import json

from .db import SessionLocal
from .schemas import BatchIn
from .services import ingest_batch

SEED_OBSERVATIONS: list[dict] = [
    {
        "observation_id": "rain-20260731-001",
        "source_type": "rainfall",
        "region_code": "330102",
        "occurred_at": "2026-08-01T03:30:00+08:00",  # 2026-07-31T19:30:00Z
        "received_at": "2026-08-01T03:38:00+08:00",
        "quality": "verified",
        "value": "42.5",
        "unit": "mm",
        "detail": "国家站雨量，已验证",
    },
    {
        "observation_id": "rain-20260731-002",
        "source_type": "rainfall",
        "region_code": "330102",
        "occurred_at": "2026-08-01T04:20:00+08:00",  # 2026-07-31T20:20:00Z
        "received_at": "2026-08-01T04:26:00+08:00",
        "quality": "missing",
        "value": None,
        "unit": "mm",
        "detail": "传输中断，缺测",
    },
    {
        "observation_id": "river-20260731-001",
        "source_type": "water_level",
        "region_code": "330102",
        "occurred_at": "2026-08-01T05:00:00+08:00",  # 2026-07-31T21:00:00Z
        "received_at": "2026-08-01T05:04:00+08:00",
        "quality": "provisional",
        "value": "5.86",
        "unit": "m",
        "detail": "临时水位",
    },
    {
        "observation_id": "rpt-20260731-001",
        "source_type": "field_report",
        "region_code": "330102",
        "occurred_at": "2026-08-01T06:30:00+08:00",  # 2026-07-31T22:30:00Z
        "received_at": "2026-08-01T06:41:00+08:00",
        "quality": "provisional",
        "value": None,
        "unit": "text",
        "detail": "道路积水，城管现场快报",
    },
    {
        "observation_id": "hz-20260731-001",
        "source_type": "hazard_point",
        "region_code": "330102",
        "occurred_at": "2026-08-01T08:00:00+08:00",  # 2026-08-01T00:00:00Z（跨 UTC 日界）
        "received_at": "2026-08-01T08:09:00+08:00",
        "quality": "verified",
        "value": None,
        "unit": "text",
        "detail": "边坡巡查关注记录",
    },
]


def main() -> None:
    session = SessionLocal()
    try:
        result = ingest_batch(
            session, BatchIn(batch_id="seed-20260731", observations=SEED_OBSERVATIONS)
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
