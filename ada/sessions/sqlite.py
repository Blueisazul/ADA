import json
import sqlite3
from pathlib import Path

from ada.sessions.models import Session


class SQLiteSessionStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, messages TEXT NOT NULL)")
            db.commit()
        finally:
            db.close()

    def save(self, session: Session) -> None:
        db = sqlite3.connect(self.path)
        try:
            db.execute("INSERT OR REPLACE INTO sessions(id, messages) VALUES (?, ?)", (session.session_id, json.dumps(session.messages)))
            db.commit()
        finally:
            db.close()

    def load(self, session_id: str) -> Session | None:
        db = sqlite3.connect(self.path)
        try:
            row = db.execute("SELECT messages FROM sessions WHERE id = ?", (session_id,)).fetchone()
        finally:
            db.close()
        return None if row is None else Session(session_id, json.loads(row[0]))

    def list_ids(self) -> list[str]:
        db = sqlite3.connect(self.path)
        try:
            rows = db.execute("SELECT id FROM sessions ORDER BY id").fetchall()
        finally:
            db.close()
        return [row[0] for row in rows]
