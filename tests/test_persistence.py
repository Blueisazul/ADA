"""
Unit Tests for ADA Local Persistence (Phase 12.8)
"""

import unittest
import tempfile
import os
import shutil
import sqlite3
import threading

from ada.persistence import (
    SQLitePersistenceStore, PersistenceError, IncompatibleSchemaError, PersistenceCorruptionError, SCHEMA_VERSION
)
from ada.persistence.sqlite import sanitize_dict
from ada.project import Project, ComponentType
from ada.task import Task, TaskPriority
from ada.planner import Plan
from ada.service.contract import ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.events import ServiceEvent, ServiceEventType


class TestSQLitePersistenceStore(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_pers_test_")
        self.db_path = os.path.join(self.temp_dir, "ada_test.db")
        self.store = SQLitePersistenceStore(self.db_path)

    def tearDown(self):
        if hasattr(self, "store") and self.store:
            self.store.close()
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_save_and_load_project_task_plan(self):
        proj = Project.create(name="Persistence Proj", workspace=self.temp_dir, description="Test description")
        proj.add_component("BackendComp", ComponentType.BACKEND, "src/backend.py", description="Backend component")

        task1 = Task.create(project_id=proj.project_id, title="Database setup", priority=TaskPriority.HIGH)
        task2 = Task.create(project_id=proj.project_id, title="API endpoints", priority=TaskPriority.NORMAL)
        task2.add_dependency(task1.task_id)

        proj.add_task(task1)
        proj.add_task(task2)

        plan = Plan.create(project_id=proj.project_id, objective="Build backend API", task_ids=[task1.task_id, task2.task_id])

        self.store.save_project(proj)
        self.store.save_plan(plan)

        loaded_proj = self.store.load_project(proj.project_id)
        self.assertIsNotNone(loaded_proj)
        self.assertEqual(loaded_proj.project_id, proj.project_id)
        self.assertEqual(loaded_proj.name, "Persistence Proj")
        self.assertEqual(len(loaded_proj.components), 1)
        self.assertEqual(len(loaded_proj.tasks), 2)

        loaded_plan = self.store.load_plan(plan.plan_id)
        self.assertIsNotNone(loaded_plan)
        self.assertEqual(loaded_plan.plan_id, plan.plan_id)
        self.assertEqual(list(loaded_plan.task_ids), [task1.task_id, task2.task_id])

    def test_secret_redaction(self):
        dirty_meta = {
            "normal_key": "public_val",
            "api_key": "secret_api_key_12345",
            "user_token": "bearer_token_abc",
            "nested": {
                "password": "my_password_xyz"
            }
        }
        sanitized = sanitize_dict(dirty_meta)
        self.assertEqual(sanitized["normal_key"], "public_val")
        self.assertEqual(sanitized["api_key"], "[REDACTED]")
        self.assertEqual(sanitized["user_token"], "[REDACTED]")
        self.assertEqual(sanitized["nested"]["password"], "[REDACTED]")

    def test_schema_versioning(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA user_version = 999;")
        conn.commit()
        conn.close()

        self.store.close()
        with self.assertRaises(IncompatibleSchemaError):
            SQLitePersistenceStore(self.db_path)

    def test_corruption_handling(self):
        self.store.close()
        with open(self.db_path, "w", encoding="utf-8") as f:
            f.write("CORRUPT_INVALID_SQLITE_HEADER_DATA")

        with self.assertRaises(PersistenceCorruptionError):
            store = SQLitePersistenceStore(self.db_path)
            store.list_projects()

    def test_concurrency_multithreaded_writes(self):
        errors = []

        def worker(idx):
            try:
                p = Project.create(name=f"Proj-{idx}", workspace=self.temp_dir)
                self.store.save_project(p)
                req = ServiceRequest.create(objective=f"Obj-{idx}", workspace=self.temp_dir, request_id=f"req-thread-{idx}")
                self.store.save_request(req, owner_principal_id="user-thread")
            except Exception as ex:
                errors.append(ex)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(errors), 0, f"Thread errors: {errors}")
        projects = self.store.list_projects()
        self.assertEqual(len(projects), 10)

    def test_interrupted_requests_recovery(self):
        req1 = ServiceRequest.create(objective="Obj 1", workspace=self.temp_dir, request_id="req-rec-1")
        self.store.save_request(req1)
        self.store.update_request_status("req-rec-1", ServiceStatus.RUNNING)

        count = self.store.recover_interrupted_requests()
        self.assertEqual(count, 1)

        resp = self.store.load_response("req-rec-1")
        self.assertIsNotNone(resp)
        self.assertEqual(resp.status, ServiceStatus.CANCELLED)
        self.assertTrue(resp.metadata.get("recovered_after_restart"))


if __name__ == "__main__":
    unittest.main()
