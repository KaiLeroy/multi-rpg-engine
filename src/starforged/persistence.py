"""SQLite smoke-test operations for a caller-supplied scratch database."""

import sqlite3
from contextlib import closing
from pathlib import Path


def initialize_smoke_database(path: Path) -> None:
    """Create and commit a fixed smoke-test record."""
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS smoke_test "
            "(id INTEGER PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO smoke_test (id, value) VALUES (1, ?) "
            "ON CONFLICT (id) DO NOTHING",
            ("bootstrap",),
        )


def reload_smoke_record(path: Path) -> str:
    """Read the smoke-test record through a new, read-only connection."""
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        row = connection.execute("SELECT value FROM smoke_test WHERE id = 1").fetchone()
        if row is None:
            raise LookupError("Smoke-test record is missing")
        return row[0]
