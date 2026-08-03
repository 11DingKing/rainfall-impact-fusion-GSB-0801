"""命令行工具：初始化数据库并写入种子数据。

用法：
    python -m app.cli init-db     # 建表（开发用；生产走 alembic upgrade head）
    python -m app.cli seed        # 写入初始五条证据
    python -m app.cli reset       # 删表重建 + 种子（仅开发）
"""

from __future__ import annotations

import sys

from .database import SessionLocal, engine
from .db_base import Base
from . import models  # noqa: F401  确保模型注册到 metadata
from .seed import seed


def init_db() -> None:
    Base.metadata.create_all(bind=engine)


def drop_db() -> None:
    Base.metadata.drop_all(bind=engine)


def run_seed() -> None:
    with SessionLocal() as session:
        seed(session)


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "init-db"
    if cmd == "init-db":
        init_db()
        print("tables created")
    elif cmd == "seed":
        init_db()
        run_seed()
        print("seed data inserted")
    elif cmd == "reset":
        drop_db()
        init_db()
        run_seed()
        print("database reset and seeded")
    else:
        print(f"unknown command: {cmd}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
