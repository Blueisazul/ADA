import tempfile
import unittest
from pathlib import Path

from ada.sessions.models import Session
from ada.sessions.sqlite import SQLiteSessionStore


class SessionTests(unittest.TestCase):
    def test_sqlite_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteSessionStore(Path(directory) / "sessions.sqlite3")
            session = Session("one", [{"role": "user", "content": "hello"}])
            store.save(session)
            self.assertEqual(store.load("one"), session)
            self.assertEqual(store.list_ids(), ["one"])
