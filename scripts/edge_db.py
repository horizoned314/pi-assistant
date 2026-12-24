#!/usr/bin/env python3
"""Shared SQLite store (notes, finance, stock watchlist + daily briefs), SD-card friendly.

Rollback journal (no WAL/-shm files), synchronous=NORMAL, a connection per command and a
commit only when data actually changes; nothing polls or writes periodically.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_ics import ROOT  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('note', 'todo')),
    text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL, done_at TEXT
);
CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY, ts TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('masuk', 'keluar')),
    category TEXT NOT NULL, amount INTEGER NOT NULL CHECK (amount > 0),
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'aktif' CHECK (status IN ('aktif', 'dihapus')),
    updated TEXT NOT NULL, synced INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS tx_ts ON transactions (ts);
CREATE TABLE IF NOT EXISTS watchlist (
    ticker TEXT PRIMARY KEY CHECK (length(ticker) = 4), added TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_briefs (
    day TEXT NOT NULL, scope TEXT NOT NULL, created TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (day, scope)
);
"""


def db_path(env=None) -> Path:
    env = os.environ if env is None else env
    if env.get("EDGE_DB_PATH"):
        return Path(env["EDGE_DB_PATH"])
    cal = Path(env.get("CALENDAR_PATH") or (ROOT / "var" / "calendar.json"))
    return cal.parent / "edge.db"


@contextmanager
def connect(env=None):
    path = db_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='stock_briefs'").fetchone():
            conn.executescript(SCHEMA)
        yield conn
        if conn.in_transaction:
            conn.commit()
    finally:
        conn.close()


def new_id(conn, table: str) -> str:
    while True:
        ident = secrets.token_hex(3)
        if not conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (ident,)).fetchone():
            return ident
