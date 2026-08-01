from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.session import SessionLocal


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_app_settings() -> Settings:
    return get_settings()
