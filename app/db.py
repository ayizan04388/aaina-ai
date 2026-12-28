import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app import config

DB_PATH = Path(__file__).resolve().parent.parent / "aaina_v2.db"
_pool = None


class Postgres:
    """SQLite jaisa istemal: `?` wali queries dono jagah chalti hain."""

    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=()):
        return self.conn.execute(sql.replace("?", "%s"), params)


def _get_pool():
    global _pool
    if _pool is None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        _pool = ConnectionPool(
            config.DATABASE_URL,
            min_size=0,  # khaali samay mein database so sake
            max_size=5,
            max_idle=60,
            check=ConnectionPool.check_connection,
            kwargs={"row_factory": dict_row},
            open=True,
        )
    return _pool


@contextmanager
def get_db():
    if config.DATABASE_URL:
        with _get_pool().connection() as conn:  # commit ya rollback khud hota hai
            yield Postgres(conn)
        return
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def now_text() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    key = (
        "BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY"
        if config.DATABASE_URL
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    owner = "user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE"
    tables = [
        f"""CREATE TABLE IF NOT EXISTS users (
            id {key},
            email TEXT UNIQUE,
            password_hash TEXT,
            is_demo INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""",
        f"""CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY, {owner}, expires_at BIGINT NOT NULL
        )""",
        f"""CREATE TABLE IF NOT EXISTS messages (
            id {key}, {owner},
            role TEXT NOT NULL CHECK (role IN ('user', 'model')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""",
        f"""CREATE TABLE IF NOT EXISTS notes (
            id {key}, {owner}, content TEXT NOT NULL, created_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS codes (
            email TEXT NOT NULL,
            purpose TEXT NOT NULL,
            code_hash TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            expires_at BIGINT NOT NULL,
            PRIMARY KEY (email, purpose)
        )""",
        """CREATE TABLE IF NOT EXISTS login_locks (
            key_hash TEXT PRIMARY KEY,
            tries INTEGER NOT NULL,
            expires_at BIGINT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS usage_counts (
            day TEXT NOT NULL,
            name TEXT NOT NULL,
            total INTEGER NOT NULL,
            PRIMARY KEY (day, name)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_messages_user ON messages (user_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_notes_user ON notes (user_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions (user_id)",
    ]
    with get_db() as db:
        for sql in tables:
            db.execute(sql)


def count_up(db, name: str) -> int:
    """Aaj ki ginti ek badhata hai aur nayi ginti lautata hai."""
    row = db.execute(
        """INSERT INTO usage_counts (day, name, total) VALUES (?, ?, 1)
        ON CONFLICT (day, name) DO UPDATE SET total = usage_counts.total + 1
        RETURNING total""",
        (now_text()[:10], name),
    ).fetchone()
    return row["total"]
