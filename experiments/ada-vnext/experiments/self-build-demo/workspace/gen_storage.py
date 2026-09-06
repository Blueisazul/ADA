with open('storage.py', 'w', encoding='utf-8') as f:
    f.write('''import sqlite3
import json
from models import TaskItem

class TaskStore:
    def __init__(self, db_path=":memory:"):
        self.conn = sqlite3.connect(db_path)
        self._init_db()

    def _init_db(self):
        with self.conn:
            self.conn.execute("CREATE TABLE IF NOT EXISTS task_items (task_id TEXT PRIMARY KEY, title TEXT, status TEXT, created_at TEXT);")

    def save_task(self, item: TaskItem):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO task_items VALUES (?, ?, ?, ?);", (item.task_id, item.title, item.status, item.created_at))

    def get_task(self, task_id: str):
        cur = self.conn.cursor()
        cur.execute("SELECT task_id, title, status, created_at FROM task_items WHERE task_id = ?;", (task_id,))
        row = cur.fetchone()
        if not row: return None
        return TaskItem(task_id=row[0], title=row[1], status=row[2], created_at=row[3])
''')
