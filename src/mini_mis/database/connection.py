"""SQLite engine creation, foreign key enforcement, and session management."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from mini_mis.database.models import Base


def _enable_sqlite_foreign_keys(dbapi_connection: Any, connection_record: Any) -> None:
    """Ensure SQLite enforces foreign key constraints on every connection."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_db_engine(db_path: Path | str) -> Engine:
    """Create a SQLAlchemy engine for the given SQLite path with FK enforcement."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{Path(db_path).as_posix()}"
    else:
        url = "sqlite:///:memory:"

    engine = create_engine(url, echo=False, future=True)
    event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    return engine


def get_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Return a configured sessionmaker bound to the engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db(db_path: Path | str) -> Engine:
    """Initialize the database schema and return the engine."""
    engine = create_db_engine(db_path)
    Base.metadata.create_all(engine)
    return engine
