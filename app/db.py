"""数据库连接。默认本地 SQLite，生产用 DATABASE_URL 指向 PostgreSQL。"""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./rainfall_fusion.db")

_connect_args = (
    # timeout：并发写入时让败者等待胜者提交（由唯一索引裁决），而非立即报 database is locked
    {"check_same_thread": False, "timeout": 30}
    if DATABASE_URL.startswith("sqlite")
    else {}
)
engine = create_engine(DATABASE_URL, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
