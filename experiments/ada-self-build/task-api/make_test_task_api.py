import json, os

code = """
import unittest
import threading
import time
import json
import urllib.request
import urllib.error
import os
import sqlite3

from task_api import init_db, TaskAPIHandler, HTTPServer, DB_FILE

class TestTaskAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.path.exists(DB_FILE):
            os.remove(DB_FILE)
        init_db()
        cls.server = HTTPServer(("127.0.0.1", 8089), TaskAPIHandler)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        time.sleep(0.2)
        cls.base_url = "http://127.0.0.1:8089"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        if os.path.exists(DB_FILE):
            os.remove(DB_FILE)

    def test_01_create_task_valid(self):
        url = f"{self.base_url}/tasks"
        payload = json.dumps({"title": "Test Task 1", "description": "Desc 1"}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 201)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["id"], 1)
            self.assertEqual(data["title"], "Test Task 1")

    def test_02_create_task_invalid_validation(self):
        url = f"{self.base_url}/tasks"
        payload = json.dumps({"title": ""}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 400)

    def test_03_get_all_tasks(self):
        url = f"{self.base_url}/tasks"
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertIsInstance(data, list)
            self.assertGreaterEqual(len(data), 1)

    def test_04_get_task_by_id(self):
        url = f"{self.base_url}/tasks/1"
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["id"], 1)
            self.assertEqual(data["title"], "Test Task 1")

    def test_05_update_task(self):
        url = f"{self.base_url}/tasks/1"
        payload = json.dumps({"title": "Updated Task 1", "status": "completed"}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="PUT")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["title"], "Updated Task 1")
            self.assertEqual(data["status"], "completed")

    def test_06_delete_task(self):
        url = f"{self.base_url}/tasks/1"
        req = urllib.request.Request(url, method="DELETE")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertIn("deleted", data["message"])

        # Confirm 404 after deletion
        req_404 = urllib.request.Request(url, method="GET")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req_404)
        self.assertEqual(cm.exception.code, 404)

if __name__ == "__main__":
    unittest.main()
"""

with open("test_task_api.py", "w", encoding="utf-8") as f:
    f.write(code.strip())
print("Created test_task_api.py successfully")
