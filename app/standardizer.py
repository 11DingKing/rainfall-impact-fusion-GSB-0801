from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from dateutil import parser as date_parser

from app.enums import QualityGrade, SourceType, STANDARD_UNITS


class ValidationError(ValueError):
    pass


def to_utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        dt = date_parser.isoparse(value)
    else:
        raise ValidationError(f"unsupported datetime value: {value!r}")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValidationError("datetime must be timezone-aware")
    return dt.astimezone(timezone.utc)


def _convert_numeric(
    source: SourceType,
    value: Any,
    unit: str | None,
    raw_value: Any,
    raw_unit: str | None,
    quality: QualityGrade,
) -> tuple[float | None, str, list[str]]:
    notes: list[str] = []
    target_unit = STANDARD_UNITS[source]

    chosen = value if value is not None else raw_value
    if quality is QualityGrade.MISSING:
        return None, target_unit, notes + ["value stored as null due to missing quality"]
    if chosen is None:
        raise ValidationError(f"{source.value} value is required unless quality=missing")

    try:
        numeric = float(chosen)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{source.value} numeric value invalid: {exc}") from exc

    if numeric < 0:
        raise ValidationError(f"{source.value} value must be non-negative")

    source_unit = (unit or raw_unit or target_unit).strip().lower()

    if source is SourceType.RAINFALL:
        if source_unit in {"mm", "millimeter", "millimeters", "毫米"}:
            factor = 1.0
        elif source_unit in {"cm", "centimeter", "centimeters", "厘米"}:
            factor = 10.0
        elif source_unit in {"m", "meter", "meters", "米"}:
            factor = 1000.0
        elif source_unit in {"in", "inch", "inches", "英寸"}:
            factor = 25.4
        else:
            raise ValidationError(f"unsupported rainfall unit: {source_unit}")
    elif source is SourceType.WATER_LEVEL:
        if source_unit in {"m", "meter", "meters", "米"}:
            factor = 1.0
        elif source_unit in {"cm", "centimeter", "centimeters", "厘米"}:
            factor = 0.01
        elif source_unit in {"mm", "millimeter", "millimeters", "毫米"}:
            factor = 0.001
        elif source_unit in {"ft", "feet", "foot"}:
            factor = 0.3048
        else:
            raise ValidationError(f"unsupported water level unit: {source_unit}")
    else:
        factor = 1.0

    converted = round(numeric * factor, 6)
    if source_unit != target_unit:
        notes.append(f"converted {numeric} {source_unit} -> {converted} {target_unit}")
    return converted, target_unit, notes


def standardize(
    source: SourceType,
    payload: dict[str, Any],
) -> dict[str, Any]:
    observation_id = str(payload["observation_id"]).strip()
    if not observation_id:
        raise ValidationError("observation_id is required")

    region_code = str(payload["region_code"]).strip()
    occurred_at = to_utc(payload["occurred_at"])
    received_at = to_utc(payload["received_at"])
    if received_at < occurred_at:
        raise ValidationError("received_at must not be earlier than occurred_at")

    raw_quality = payload.get("quality", QualityGrade.PROVISIONAL)
    try:
        quality = QualityGrade(raw_quality)
    except ValueError as exc:
        raise ValidationError(f"unsupported quality: {raw_quality}") from exc

    corrects = payload.get("corrects_observation_id")
    if corrects:
        corrects = str(corrects).strip() or None

    notes: list[str] = []
    station_id = payload.get("station_id") or payload.get("point_id") or payload.get("reporter")

    if source in (SourceType.RAINFALL, SourceType.WATER_LEVEL):
        value, unit, conv_notes = _convert_numeric(
            source,
            payload.get("value"),
            payload.get("unit"),
            payload.get("raw_value"),
            payload.get("raw_unit"),
            quality,
        )
        notes.extend(conv_notes)

        if quality is QualityGrade.VERIFIED and value is None:
            raise ValidationError("verified observation must carry a numeric value")
        if quality is QualityGrade.MISSING:
            value = None
            notes.append("null preserved distinctly from zero")
        if value is not None and value == 0.0:
            notes.append("zero value recorded as numeric 0 (distinct from missing)")
    else:
        if source is SourceType.FIELD_REPORT:
            value = str(payload.get("value", "")).strip()
            if not value:
                raise ValidationError("field report value/text is required")
            unit = STANDARD_UNITS[source]
            if payload.get("severity"):
                notes.append(f"severity={payload['severity']}")
        elif source is SourceType.HAZARD_POINT:
            value = str(payload.get("value") or "watch").strip().lower()
            allowed = {"watch", "attention", "alert", "cleared"}
            if value not in allowed:
                raise ValidationError(f"hazard status must be one of {sorted(allowed)}")
            unit = STANDARD_UNITS[source]
        else:
            value = payload.get("value")
            unit = STANDARD_UNITS[source]

    if corrects:
        if quality is QualityGrade.MISSING or quality is QualityGrade.REJECTED:
            raise ValidationError(
                "corrections must carry an actionable quality (verified/corrected/provisional/estimated)"
            )
        notes.append(f"replaces observation {corrects}")

    extra = payload.get("extra") or {}

    def _json_safe(v: Any) -> Any:
        if isinstance(v, datetime):
            return v.astimezone(timezone.utc).isoformat()
        if isinstance(v, dict):
            return {k: _json_safe(val) for k, val in v.items()}
        if isinstance(v, list):
            return [_json_safe(x) for x in v]
        return v

    raw_payload = {
        k: _json_safe(v) for k, v in payload.items()
        if k not in {"extra"}
    }
    if extra:
        raw_payload["extra"] = _json_safe(extra)
    raw_payload["standardization_notes"] = notes

    return {
        "observation_id": observation_id,
        "source_type": source,
        "region_code": region_code,
        "station_id": station_id,
        "occurred_at": occurred_at,
        "received_at": received_at,
        "quality": quality,
        "value": value,
        "unit": unit,
        "raw_payload": raw_payload,
        "notes": notes,
        "corrects_observation_id": corrects,
        "is_correction": bool(corrects),
    }
