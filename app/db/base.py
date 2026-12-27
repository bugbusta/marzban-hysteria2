import os

import tuning
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from config import (
    SQLALCHEMY_DATABASE_URL,
    SQLALCHEMY_POOL_SIZE,
    SQLIALCHEMY_MAX_OVERFLOW,
)

IS_SQLITE = SQLALCHEMY_DATABASE_URL.startswith('sqlite')

if IS_SQLITE:
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL,
        connect_args={"check_same_thread": False, "timeout": 30},
        # SQLite connections are cheap; the default 5+10 was exhausted by ~15 simultaneous dashboard/subscription requests
        pool_size=int(os.environ.get("SQLITE_POOL_SIZE", "20")), max_overflow=int(os.environ.get("SQLITE_POOL_OVERFLOW", "40")),
        pool_timeout=15,
    )

    if os.environ.get("SQLITE_TUNING", "1") != "0":
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record):
            """Concurrent readers (dashboard, subscriptions, auth) no longer block on the background jobs' writes.
            WAL + NORMAL sync is the standard safe combination (a crash can lose the last transaction at worst,
            never corrupt the file). Set SQLITE_TUNING=0 to keep SQLite's defaults."""
            cur = dbapi_connection.cursor()
            try:
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.execute("PRAGMA busy_timeout=30000")
                pr = tuning.sqlite_pragmas()  # sized from the RAM this process may use (see tuning.py), env can override
                cur.execute(f"PRAGMA cache_size=-{pr['cache_kib']}")
                cur.execute(f"PRAGMA mmap_size={pr['mmap']}")
                cur.execute("PRAGMA temp_store=MEMORY")
            finally:
                cur.close()
else:
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL,
        pool_size=SQLALCHEMY_POOL_SIZE,
        max_overflow=SQLIALCHEMY_MAX_OVERFLOW,
        pool_recycle=3600,
        pool_timeout=10
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass
