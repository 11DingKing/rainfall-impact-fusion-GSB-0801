"""pytest 公共夹具。

* 默认在内存/临时 SQLite 上测试。
* 若设置了 ``FUSION_TEST_PG_URL``，同一批测试也会在 PostgreSQL 上运行
  （参数化 fixture ``db_url``），从而验证 SQLite / PostgreSQL 行为一致。
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.db_base import Base
from app import models  # noqa: F401  注册模型


def _db_urls() -> list[str]:
    urls = ["sqlite+pysqlite:///:memory:"]
    pg = os.environ.get("FUSION_TEST_PG_URL")
    if pg:
        urls.append(pg)
    return urls


@pytest.fixture(params=_db_urls())
def db_url(request) -> str:
    return request.param


@pytest.fixture
def engine(db_url):
    kwargs: dict = {"future": True}
    if db_url.startswith("sqlite"):
        # 内存库需共享同一连接，否则每次连接都是空库。
        from sqlalchemy.pool import StaticPool

        kwargs["connect_args"] = {"check_same_thread": False}
        kwargs["poolclass"] = StaticPool
    eng = create_engine(db_url, **kwargs)
    if db_url.startswith("sqlite"):

        @event.listens_for(eng, "connect")
        def _fk(dbapi_conn, _rec):  # noqa: ANN001
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture
def session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture
def session(session_factory):
    s = session_factory()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def region() -> str:
    # 每个测试用独立地区编码，避免用例间相互影响。
    return "R" + uuid.uuid4().hex[:8]
