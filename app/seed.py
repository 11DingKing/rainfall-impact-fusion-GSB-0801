"""初始数据（种子）。

五条初始证据（均带地区编码、发生时间、接收时间，时间为带时区 RFC3339）：
1. 42.5 毫米、已验证雨量；
2. 值为 null、质量 missing 的雨量（缺测，绝不等同 0）；
3. 5.86 米、临时（provisional）水位；
4. 一条道路积水现场快报；
5. 一个边坡关注隐患点记录。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from .enums import Quality, SourceType
from .schemas import ObservationIn
from .service import ingest_batch

REGION = "330100"  # 示例地区编码（杭州市）

SEED_PAYLOADS: list[ObservationIn] = [
    ObservationIn(
        source_type=SourceType.RAINFALL,
        region_code=REGION,
        occurred_at="2026-08-01T08:00:00+08:00",
        received_at="2026-08-01T08:05:00+08:00",
        quality=Quality.VERIFIED,
        value=42.5,
        unit="mm",
        external_id="rain-20260801-001",
        attributes={"station": "R-hz-001"},
    ),
    ObservationIn(
        source_type=SourceType.RAINFALL,
        region_code=REGION,
        occurred_at="2026-08-01T09:00:00+08:00",
        received_at="2026-08-01T09:04:00+08:00",
        quality=Quality.MISSING,
        value=None,  # 缺测：数值为 null，不得写 0
        unit="mm",
        attributes={"station": "R-hz-002", "reason": "sensor_offline"},
    ),
    ObservationIn(
        source_type=SourceType.WATER_LEVEL,
        region_code=REGION,
        occurred_at="2026-08-01T08:30:00+08:00",
        received_at="2026-08-01T08:33:00+08:00",
        quality=Quality.PROVISIONAL,
        value=5.86,
        unit="m",
        attributes={"station": "W-hz-010", "river": "东苕溪"},
    ),
    ObservationIn(
        source_type=SourceType.FIELD_REPORT,
        region_code=REGION,
        occurred_at="2026-08-01T08:45:00+08:00",
        received_at="2026-08-01T08:50:00+08:00",
        quality=Quality.PROVISIONAL,
        value=2,  # 无量纲：积水严重程度分级
        unit=None,
        attributes={"category": "flooding", "text": "文一路地道积水约40cm，车辆通行受阻"},
    ),
    ObservationIn(
        source_type=SourceType.HAZARD_POINT,
        region_code=REGION,
        occurred_at="2026-08-01T08:20:00+08:00",
        received_at="2026-08-01T08:25:00+08:00",
        quality=Quality.PROVISIONAL,
        value=1,  # 无量纲：关注等级
        unit=None,
        attributes={"hazard_type": "slope", "text": "留下街道某边坡出现渗水，需关注"},
    ),
]


def seed(session: Session) -> None:
    """幂等写入初始数据。重复调用不会产生重复行（依赖 dedup_key）。"""
    ingest_batch(session, SEED_PAYLOADS)
    session.commit()
