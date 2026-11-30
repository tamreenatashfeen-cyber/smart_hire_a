"""SQLite access. All connections are created here so that foreign keys are
always enforced and the rest of the code never opens the database itself."""
import sqlite3
from pathlib import Path

from flask import current_app, g


def connect(path):
    """Open a new connection. Also used by background threads (they must not
    share the request connection)."""
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# Columns added after the first release. CREATE TABLE IF NOT EXISTS does not
# touch a table that already exists, so older databases get them here.
# (table, column, definition)
_ADDED_COLUMNS = [
    ("applications", "resume_original_name", "TEXT"),
    ("email_logs", "error_message", "TEXT"),
]


def _migrate(conn):
    """Add any column an older database is missing. Safe to run repeatedly."""
    for table, column, definition in _ADDED_COLUMNS:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:  # names come from the constant above, not from users
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db():
    """Create any missing tables and indexes, then bring older databases up
    to date. Safe to run on every start."""
    schema = (Path(current_app.root_path).parent / "schema.sql").read_text(encoding="utf-8")
    db_path = Path(current_app.config["DATABASE"])
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(str(db_path))
    try:
        # WAL lets the web request and the background AI worker use the
        # database at the same time without "database is locked" errors.
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(schema)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()


def init_app(app):
    app.teardown_appcontext(close_db)
