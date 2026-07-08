"""SQLite-Log aller Bot-Nachrichten (Input & Output) – Datenquelle für das Dashboard."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    source    TEXT NOT NULL,   -- 'telegram' | 'dashboard'
    direction TEXT NOT NULL,   -- 'in' (vom Nutzer) | 'out' (vom Agenten)
    kind      TEXT NOT NULL,   -- 'text' | 'voice' | 'attachment' | 'system'
    content   TEXT NOT NULL
);
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(_SCHEMA)
    return conn


def log_message(db_path: Path, source: str, direction: str, kind: str, content: str) -> int:
    """Schreibt eine Nachricht ins Log und gibt ihre ID zurück."""
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO messages (ts, source, direction, kind, content) VALUES (?, ?, ?, ?, ?)",
            (time.time(), source, direction, kind, content),
        )
        return cur.lastrowid


def fetch_messages(db_path: Path, after_id: int = 0, limit: int = 500) -> list[dict]:
    """Liefert Nachrichten mit id > after_id, aufsteigend sortiert."""
    with _connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, ts, source, direction, kind, content FROM messages "
            "WHERE id > ? ORDER BY id ASC LIMIT ?",
            (after_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
