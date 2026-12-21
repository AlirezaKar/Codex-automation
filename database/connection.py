from __future__ import annotations

from pathlib import Path
from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def make_engine(path: str = "data/state.db"):
    db_path = Path(path)
    if path != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    url = "sqlite:///:memory:" if path == ":memory:" else f"sqlite:///{db_path.resolve().as_posix()}"
    engine = create_engine(url, connect_args={"check_same_thread": False}, future=True)

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    return engine


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db(target_engine=None):
    from database import models  # noqa: F401
    Base.metadata.create_all(target_engine or engine)
