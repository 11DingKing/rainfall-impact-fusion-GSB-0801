"""配置：数据库 URL 等。本地默认 SQLite，可用环境变量切换到 PostgreSQL。"""

from __future__ import annotations

import os
from functools import lru_cache


class Settings:
    """运行期配置。生产上通过环境变量 ``FUSION_DATABASE_URL`` 注入 PostgreSQL DSN。"""

    def __init__(self) -> None:
        # 本地测试默认使用文件型 SQLite；schema 与行为与 PostgreSQL 兼容。
        self.database_url: str = os.environ.get(
            "FUSION_DATABASE_URL", "sqlite+pysqlite:///./fusion.db"
        )
        # SQLite 需要 check_same_thread=False 以配合多线程测试客户端。
        self.sql_echo: bool = os.environ.get("FUSION_SQL_ECHO", "0") == "1"

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    return Settings()
