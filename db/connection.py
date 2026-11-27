import sqlite3
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path

DB_PATH = str(Path(__file__).parent / "ewise.db")

def utc_now():
    """Server clock, UTC ISO-8601 with trailing Z."""
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')

def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn

def db_dep():
    conn = get_conn()
    try: yield conn
    finally: conn.close()

@contextmanager
def write_tx(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise