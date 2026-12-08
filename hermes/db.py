import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def connection(path: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with connection(path) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                plan TEXT NOT NULL CHECK (plan IN ('mensal', 'semestral', 'anual')),
                created_at INTEGER NOT NULL,
                subscription_id TEXT UNIQUE,
                status TEXT NOT NULL DEFAULT 'pending',
                paid_until INTEGER,
                revision INTEGER NOT NULL DEFAULT 0
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_open_order ON orders(owner)
                WHERE status NOT IN ('canceled', 'incomplete_expired');
            CREATE INDEX IF NOT EXISTS owner_history ON orders(owner, created_at);
            CREATE TABLE IF NOT EXISTS processed_events (
                event_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL REFERENCES orders(id),
                event_type TEXT NOT NULL,
                processed_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS simulated_subscriptions (
                order_id TEXT PRIMARY KEY REFERENCES orders(id),
                period_end INTEGER NOT NULL,
                delivered INTEGER NOT NULL DEFAULT 0
            );
        """)
