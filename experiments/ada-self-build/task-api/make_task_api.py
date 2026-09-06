import json, os

code = """
import json
from http.server import HTTPServer, BaseHTTPRequestHandler
import sqlite3
from urllib.parse import parse_qs, urlparse

DB_FILE = "tasks.db"

def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''
    CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT,
        status TEXT DEFAULT "pending"
    );
    ''')
    conn.commit()
    conn.close()

class TaskAPIHandler(BaseHTTPRequestHandler):
    def _send_json(self, status_code, data):
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode("utf-8"))

    def _send_error(self, status_code, message):
        self._send_json(status_code, {"error": message})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/tasks" or path == "/tasks/":
            conn = sqlite3.connect(DB_FILE)
            c = conn.cursor()
            c.execute("SELECT id, title, description, status FROM tasks")
            rows = c.fetchall()
            conn.close()
            tasks = [{"id": r[0], "title": r[1], "description": r[2], "status": r[3]} for r in rows]
            self._send_json(200, tasks)
        elif path.startswith("/tasks/"):
            parts = path.split("/")
            if len(parts) == 3 and parts[2].isdigit():
                task_id = int(parts[2])
                conn = sqlite3.connect(DB_FILE)
                c = conn.cursor()
                c.execute("SELECT id, title, description, status FROM tasks WHERE id = ?", (task_id,))
                row = c.fetchone()
                conn.close()
                if row:
                    self._send_json(200, {"id": row[0], "title": row[1], "description": row[2], "status": row[3]})
                else:
                    self._send_error(404, f"Task {task_id} not found")
            else:
                self._send_error(400, "Invalid task ID format")
        else:
            self._send_error(404, "Endpoint not found")

    def do_POST(self):
        if self.path in ("/tasks", "/tasks/"):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            try:
                data = json.loads(body)
            except Exception:
                return self._send_error(400, "Invalid JSON body")

            title = data.get("title")
            if not title or not isinstance(title, str) or not title.strip():
                return self._send_error(400, "Field 'title' is required and must be a non-empty string")

            desc = data.get("description", "")
            status = data.get("status", "pending")

            conn = sqlite3.connect(DB_FILE)
            c = conn.cursor()
            c.execute("INSERT INTO tasks (title, description, status) VALUES (?, ?, ?)", (title.strip(), desc, status))
            task_id = c.lastrowid
            conn.commit()
            conn.close()

            self._send_json(201, {"id": task_id, "title": title.strip(), "description": desc, "status": status})
        else:
            self._send_error(404, "Endpoint not found")

    def do_PUT(self):
        if self.path.startswith("/tasks/"):
            parts = self.path.split("/")
            if len(parts) == 3 and parts[2].isdigit():
                task_id = int(parts[2])
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                try:
                    data = json.loads(body)
                except Exception:
                    return self._send_error(400, "Invalid JSON body")

                conn = sqlite3.connect(DB_FILE)
                c = conn.cursor()
                c.execute("SELECT id, title, description, status FROM tasks WHERE id = ?", (task_id,))
                existing = c.fetchone()
                if not existing:
                    conn.close()
                    return self._send_error(404, f"Task {task_id} not found")

                new_title = data.get("title", existing[1])
                new_desc = data.get("description", existing[2])
                new_status = data.get("status", existing[3])

                c.execute("UPDATE tasks SET title = ?, description = ?, status = ? WHERE id = ?", (new_title, new_desc, new_status, task_id))
                conn.commit()
                conn.close()
                self._send_json(200, {"id": task_id, "title": new_title, "description": new_desc, "status": new_status})
            else:
                self._send_error(400, "Invalid task ID format")
        else:
            self._send_error(404, "Endpoint not found")

    def do_DELETE(self):
        if self.path.startswith("/tasks/"):
            parts = self.path.split("/")
            if len(parts) == 3 and parts[2].isdigit():
                task_id = int(parts[2])
                conn = sqlite3.connect(DB_FILE)
                c = conn.cursor()
                c.execute("SELECT id FROM tasks WHERE id = ?", (task_id,))
                if not c.fetchone():
                    conn.close()
                    return self._send_error(404, f"Task {task_id} not found")

                c.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
                conn.commit()
                conn.close()
                self._send_json(200, {"message": f"Task {task_id} deleted successfully"})
            else:
                self._send_error(400, "Invalid task ID format")
        else:
            self._send_error(404, "Endpoint not found")

if __name__ == "__main__":
    init_db()
    server = HTTPServer(("127.0.0.1", 8088), TaskAPIHandler)
    print("Serving REST API on http://127.0.0.1:8088")
    server.serve_forever()
"""

with open("task_api.py", "w", encoding="utf-8") as f:
    f.write(code.strip())
print("Created task_api.py successfully")
