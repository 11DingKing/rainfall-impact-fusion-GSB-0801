"""测试基础设施。

默认使用临时 SQLite 文件；设置 TEST_DATABASE_URL 可在 PostgreSQL 上复跑同一套测试：

    docker run -d --name pg-fusion -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:17
    TEST_DATABASE_URL="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/postgres" python -m pytest

表结构通过真实的 Alembic 迁移（upgrade head）创建，两种数据库走完全相同的代码路径。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]


def reset_database(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM event_members"))
        conn.execute(text("DELETE FROM impact_events"))
        conn.execute(text("DELETE FROM observations"))


@pytest.fixture(scope="session")
def database_url(tmp_path_factory) -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        url = f"sqlite:///{tmp_path_factory.mktemp('db') / 'fusion_test.db'}"
    return url


@pytest.fixture(scope="session")
def engine(database_url):
    os.environ["DATABASE_URL"] = database_url  # alembic env.py 读取
    eng = create_engine(
        database_url,
        connect_args=(
            {"check_same_thread": False, "timeout": 30}
            if database_url.startswith("sqlite")
            else {}
        ),
    )
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture()
def client(engine):
    from app.db import get_session
    from app.main import app

    reset_database(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_session] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def reset(engine):
    def _do() -> None:
        reset_database(engine)

    return _do
