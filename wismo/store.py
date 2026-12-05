"""Cases and chats saved to SQLite (standard library), so a restart keeps the ops history.

One small file, written through on every change. A real deployment would use Postgres and a queue;
the interface (save a case, add a message, load everything) stays the same.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path


class Store:
    def __init__(self, path: str | Path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS messages (session TEXT, sender TEXT, text TEXT, at TEXT);
            CREATE TABLE IF NOT EXISTS cases (id TEXT PRIMARY KEY, created TEXT, data TEXT);
        """)

    def add_message(self, session: str, message: dict) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT INTO messages VALUES (?, ?, ?, ?)",
                            (session, message["sender"], message["text"], message["at"]))

    def save_case(self, case: dict) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO cases VALUES (?, ?, ?)",
                            (case["id"], case["created"], json.dumps(case)))

    def load(self) -> tuple[dict[str, list[dict]], list[dict]]:
        """(chats by session, cases oldest first)."""
        chats: dict[str, list[dict]] = {}
        for session, sender, text, at in self.db.execute("SELECT * FROM messages ORDER BY rowid"):
            chats.setdefault(session, []).append({"sender": sender, "text": text, "at": at})
        cases = [json.loads(row[0]) for row in self.db.execute("SELECT data FROM cases ORDER BY created, rowid")]
        return chats, cases
