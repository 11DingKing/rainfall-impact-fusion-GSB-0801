from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


def make_engine(database_url: str | None = None, *, echo: bool | None = None) -> Engine:
    settings = get_settings()
    url = database_url or settings.database_url
    echo_sql = settings.echo_sql if echo is None else echo
    connect_args: dict[str, object] = {}
    if url.startswith("sqlite"):
        # Allow cross-thread usage (FastAPI / tests) and make a competing writer
        # wait up to 30s instead of failing immediately with "database is locked",
        # so concurrent corrections serialize cleanly and the loser observes the
        # winner's committed state.
        connect_args["check_same_thread"] = False
        connect_args["timeout"] = 30
    engine = create_engine(url, echo=echo_sql, future=True, connect_args=connect_args)

    if url.startswith("sqlite") and ":memory:" not in url:

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn, _) -> None:  # type: ignore[no-untyped-def]
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()

    return engine


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
