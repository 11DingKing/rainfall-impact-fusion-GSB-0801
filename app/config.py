from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="FUSION_",
        extra="ignore",
    )

    database_url: str = Field(
        default="sqlite+pysqlite:///./fusion.db",
        description="SQLAlchemy database URL. Use sqlite+pysqlite:/// for local tests, "
        "postgresql+psycopg://user:pass@host/db for production.",
    )
    echo_sql: bool = False

    event_gap_minutes: int = Field(
        default=360,
        description="Maximum gap (minutes) between consecutive observations to be grouped "
        "into the same impact event. Gap-based clustering is independent of UTC day boundaries.",
    )
    auto_aggregate: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
