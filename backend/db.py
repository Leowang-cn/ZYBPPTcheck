"""SQLite engine, WAL setup, and session helpers."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from .models import Base


def _migrate_issue_columns(engine: Engine) -> None:
    """Add review editing metadata to existing SQLite databases."""
    if engine.dialect.name != "sqlite":
        return
    additions = {
        "source": "VARCHAR(16) NOT NULL DEFAULT 'model'",
        "edited_by_user": "BOOLEAN NOT NULL DEFAULT 0",
        "sources": "JSON NOT NULL DEFAULT '[]'",
        "confidence": "FLOAT NOT NULL DEFAULT 0.5",
        "evidence": "TEXT",
    }
    with engine.begin() as connection:
        columns = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(issue)")
        }
        for name, definition in additions.items():
            if name not in columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE issue ADD COLUMN {name} {definition}"
                )


def create_database(database_url: str) -> tuple[Engine, sessionmaker]:
    connect_args = (
        {"check_same_thread": False}
        if database_url.startswith("sqlite")
        else {}
    )
    parsed_url = make_url(database_url)
    if parsed_url.drivername.startswith(
        "sqlite"
    ) and parsed_url.database not in {
        None,
        ":memory:",
    }:
        Path(parsed_url.database).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        database_url, connect_args=connect_args, future=True
    )
    if database_url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def enable_wal(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    Base.metadata.create_all(engine)
    _migrate_issue_columns(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)
