"""What budget windows must remember across a restart.

These tables are created on demand instead of as a numbered migration: a stable
version refuses a database with a newer migration, and people must be able to
return from a nightly build.
"""

import json

from app.services import database


def create_tables() -> None:
    with database.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS budget_window_state (name TEXT PRIMARY KEY, value_json TEXT NOT NULL)")
        db.execute(
            """CREATE TABLE IF NOT EXISTS budget_window_usage (
                user_id TEXT PRIMARY KEY, occurrence TEXT NOT NULL,
                total INTEGER NOT NULL, used INTEGER NOT NULL)"""
        )


def load() -> dict:
    with database.connect(read_only=True) as db:
        return {row["name"]: json.loads(row["value_json"]) for row in db.execute("SELECT * FROM budget_window_state")}


def save(**values) -> None:
    """Store each value; ``None`` forgets it."""
    with database.connect() as db:
        for name, value in values.items():
            if value is None:
                db.execute("DELETE FROM budget_window_state WHERE name=?", (name,))
            else:
                db.execute("INSERT OR REPLACE INTO budget_window_state VALUES (?, ?)", (name, json.dumps(value)))


def load_usage() -> dict[str, tuple[str, int, int]]:
    with database.connect(read_only=True) as db:
        return {row["user_id"]: (row["occurrence"], row["total"], row["used"]) for row in db.execute("SELECT * FROM budget_window_usage")}


def save_usage(rows: dict[str, tuple[str, int, int]]) -> None:
    with database.connect() as db:
        db.executemany("INSERT OR REPLACE INTO budget_window_usage VALUES (?, ?, ?, ?)", [(user, *row) for user, row in rows.items()])
