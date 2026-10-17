"""Local translation history (SQLite)."""

import sqlite3
import time
from dataclasses import dataclass

from .config import DATA_DIR

MAX_ENTRIES = 1000


@dataclass
class Entry:
    id: int
    created: float
    source_text: str
    target_text: str
    source_lang: str
    target_lang: str


class History:
    def __init__(self, path=None):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path or DATA_DIR / "history.sqlite3", check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY, created REAL NOT NULL,
            source_text TEXT NOT NULL, target_text TEXT NOT NULL,
            source_lang TEXT NOT NULL, target_lang TEXT NOT NULL)""")
        self.db.commit()

    def add(self, source_text: str, target_text: str, source_lang: str, target_lang: str) -> None:
        last = self.db.execute(
            "SELECT id, source_text, target_lang FROM history ORDER BY id DESC LIMIT 1").fetchone()
        # Typing in the quick window re-translates as the text grows; keep only the final version.
        if last and last[2] == target_lang and (source_text.startswith(last[1]) or last[1].startswith(source_text)):
            self.db.execute("""UPDATE history SET created=?, source_text=?, target_text=?, source_lang=?
                               WHERE id=?""", (time.time(), source_text, target_text, source_lang, last[0]))
        else:
            self.db.execute("""INSERT INTO history (created, source_text, target_text, source_lang, target_lang)
                               VALUES (?, ?, ?, ?, ?)""",
                            (time.time(), source_text, target_text, source_lang, target_lang))
        self.db.execute("""DELETE FROM history WHERE id NOT IN
                           (SELECT id FROM history ORDER BY id DESC LIMIT ?)""", (MAX_ENTRIES,))
        self.db.commit()

    def search(self, query: str = "", limit: int = 200) -> list[Entry]:
        sql = "SELECT * FROM history"
        params: tuple = ()
        if query:
            sql += " WHERE source_text LIKE ? OR target_text LIKE ?"
            params = (f"%{query}%", f"%{query}%")
        sql += " ORDER BY id DESC LIMIT ?"
        return [Entry(*row) for row in self.db.execute(sql, (*params, limit))]

    def delete(self, entry_id: int) -> None:
        self.db.execute("DELETE FROM history WHERE id=?", (entry_id,))
        self.db.commit()

    def clear(self) -> None:
        self.db.execute("DELETE FROM history")
        self.db.commit()
