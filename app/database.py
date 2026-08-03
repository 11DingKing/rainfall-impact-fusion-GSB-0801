"""数据库引擎与会话工厂。"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings


def _make_engine() -> Engine:
    settings = get_settings()
    kwargs: dict = {"echo": settings.sql_echo, "future": True}
    if settings.is_sqlite:
        # 允许跨线程使用（FastAPI TestClient / uvicorn 线程池）。
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(settings.database_url, **kwargs)
    if settings.is_sqlite:
        _enable_sqlite_fk(engine)
    return engine


def _enable_sqlite_fk(engine: Engine) -> None:
    """SQLite 默认不强制外键，这里显式打开，行为对齐 PostgreSQL。"""

    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


engine: Engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


def get_session() -> Iterator[Session]:
    """FastAPI 依赖：提供一个请求级会话。"""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
