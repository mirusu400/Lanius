"""Build a real historical schema for upgrade and import fixtures."""

import sqlite3

from app.db.schema import _MIGRATIONS, register_functions, register_search_functions


def create_legacy_schema(conn: sqlite3.Connection, version: int) -> None:
    register_functions(conn)
    register_search_functions(conn)
    conn.execute("PRAGMA recursive_triggers=ON")
    for number in range(1, version + 1):
        for statement in _MIGRATIONS[number]:
            conn.execute(statement)
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
