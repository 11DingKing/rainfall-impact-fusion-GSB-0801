"""API 测试：接入、检索、详情、OpenAPI、校验错误。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db_base import Base
from app.database import get_session
from app.main import app
from app import models  # noqa: F401


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine, expire_on_commit=False)

    def _override():
        s = TestingSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_session] = _override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    engine.dispose()


def _payload(**kw):
    base = {
        "source_type": "rainfall",
        "region_code": "330100",
        "occurred_at": "2026-08-01T08:00:00+08:00",
        "received_at": "2026-08-01T08:05:00+08:00",
        "quality": "verified",
        "value": 42.5,
        "unit": "mm",
    }
    base.update(kw)
    return base


def test_ingest_and_list_open_event(client):
    r = client.post("/observations", json={"observations": [_payload()]})
    assert r.status_code == 201
    assert len(r.json()["inserted"]) == 1

    r2 = client.get("/impact-events")
    assert r2.status_code == 200
    items = r2.json()["items"]
    assert len(items) == 1
    assert items[0]["status"] == "open"
    assert items[0]["summary"]["max_rainfall_mm"] == 42.5
    assert items[0]["window_start"].endswith("Z")  # RFC3339 UTC


def test_event_detail_and_explanation(client):
    client.post("/observations", json={"observations": [
        _payload(),
        _payload(source_type="water_level", value=5.86, unit="m",
                 occurred_at="2026-08-01T08:30:00+08:00",
                 received_at="2026-08-01T08:33:00+08:00", quality="provisional"),
    ]})
    ev = client.get("/impact-events").json()["items"][0]
    detail = client.get(f"/impact-events/{ev['id']}")
    assert detail.status_code == 200
    body = detail.json()
    assert len(body["explanation"]) == 2
    assert len(body["evidence"]) == 2


def test_missing_quality_requires_null_value(client):
    r = client.post("/observations", json={"observations": [
        _payload(quality="missing", value=None),
    ]})
    assert r.status_code == 201  # 合法：缺测 + null

    bad = client.post("/observations", json={"observations": [
        _payload(quality="missing", value=0.0),
    ]})
    assert bad.status_code == 422  # 缺测不得带数值（含 0）


def test_naive_datetime_rejected(client):
    r = client.post("/observations", json={"observations": [
        _payload(occurred_at="2026-08-01T08:00:00"),  # 无时区
    ]})
    assert r.status_code == 422


def test_search_by_source_type(client):
    client.post("/observations", json={"observations": [_payload()]})
    r = client.get("/observations", params={"source_type": "rainfall"})
    assert len(r.json()["items"]) == 1
    r2 = client.get("/observations", params={"source_type": "water_level"})
    assert len(r2.json()["items"]) == 0


def test_openapi_available(client):
    r = client.get("/openapi.json")
    assert r.status_code == 200
    spec = r.json()
    assert "/observations" in spec["paths"]
    assert "/corrections" in spec["paths"]
    assert "/impact-events/{event_id}" in spec["paths"]


def test_duplicate_replay_via_api_idempotent(client):
    p = _payload()
    client.post("/observations", json={"observations": [p]})
    r = client.post("/observations", json={"observations": [p, p]})
    assert r.json()["inserted"] == []
    assert len(client.get("/observations").json()["items"]) == 1


def test_correction_endpoint_and_stale_conflict(client):
    # 落一条带 external_id 的原始雨量。
    client.post("/observations", json={"observations": [
        _payload(external_id="rain-001", value=40.0),
    ]})
    # 提交修正 003（预期前驱=rain-001）。
    ok = client.post("/corrections", json={
        "predecessor_external_id": "rain-001",
        "expected_predecessor_external_id": "rain-001",
        "correction": _payload(external_id="rain-003", value=43.0,
                               received_at="2026-08-01T09:30:00+08:00"),
    })
    assert ok.status_code == 201
    # 竞争修正 004 仍以为前驱=rain-001（陈旧）→ 稳定 409。
    conflict = client.post("/corrections", json={
        "predecessor_external_id": "rain-001",
        "expected_predecessor_external_id": "rain-001",
        "correction": _payload(external_id="rain-004", value=41.0,
                               received_at="2026-08-01T09:31:00+08:00"),
    })
    assert conflict.status_code == 409
    assert conflict.json()["code"] in {"predecessor_mismatch", "correction_conflict"}
    # 原记录未被覆盖；有效值取修正后的 43.0。
    ev = client.get("/impact-events").json()["items"][0]
    assert ev["summary"]["max_rainfall_mm"] == 43.0
