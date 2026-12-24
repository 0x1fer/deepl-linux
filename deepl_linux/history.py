"""Local translation history (SQLite)."""

import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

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
        # The history holds everything the user translated, so keep it private.
        DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        DATA_DIR.chmod(0o700)
        path = Path(path or DATA_DIR / "history.sqlite3")
        # Create the file before SQLite does, so it is never readable by others (journals copy its mode).
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        path.chmod(0o600)
        self._last_id = 0
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY, created REAL NOT NULL,
            source_text TEXT NOT NULL, target_text TEXT NOT NULL,
            source_lang TEXT NOT NULL, target_lang TEXT NOT NULL)""")
        self.db.commit()

    def add(self, source_text: str, target_text: str, source_lang: str, target_lang: str,
            replace_id: int | None = None) -> int:
        """Store a translation and return its id.

        With replace_id only that entry is updated (a new one is added if it was deleted).
        """
        values = (time.time(), source_text, target_text, source_lang, target_lang)
        if replace_id is not None:
            updated = self.db.execute(
                """UPDATE history SET created=?, source_text=?, target_text=?, source_lang=?, target_lang=?
                   WHERE id=?""", (*values, replace_id)).rowcount
            if updated:
                self.db.commit()
                return replace_id
        # SQLite reuses the highest id after a delete; a caller still holding it as
        # replace_id would then overwrite an unrelated entry.
        newest = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM history").fetchone()[0]
        self._last_id = max(newest, self._last_id) + 1
        self.db.execute("""INSERT INTO history (id, created, source_text, target_text, source_lang, target_lang)
                           VALUES (?, ?, ?, ?, ?, ?)""", (self._last_id, *values))
        self.db.execute("""DELETE FROM history WHERE id NOT IN
                           (SELECT id FROM history ORDER BY id DESC LIMIT ?)""", (MAX_ENTRIES,))
        self.db.commit()
        return self._last_id

    def search(self, query: str = "", limit: int = 200) -> list[Entry]:
        sql = "SELECT * FROM history"
        params: tuple = ()
        if query:
            # % and _ are ordinary characters in a search box.
            literal = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            sql += " WHERE source_text LIKE ? ESCAPE '\\' OR target_text LIKE ? ESCAPE '\\'"
            params = (f"%{literal}%", f"%{literal}%")
        sql += " ORDER BY id DESC LIMIT ?"
        return [Entry(*row) for row in self.db.execute(sql, (*params, limit))]

    def delete(self, entry_id: int) -> None:
        self.db.execute("DELETE FROM history WHERE id=?", (entry_id,))
        self.db.commit()

    def clear(self) -> None:
        self.db.execute("DELETE FROM history")
        self.db.commit()
