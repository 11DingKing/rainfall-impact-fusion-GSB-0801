from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="FUSION_",
        extra="ignore",
    )

    database_url: str = "sqlite+pysqlite:///./fusion.db"
    event_window_minutes: int = 360
    echo_sql: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
