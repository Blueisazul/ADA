"""
ADA vNext — SQLite Persistence & Restart Recovery Unit Tests
"""

import unittest
import tempfile
import os

from ada_vnext.core.models import Project, TaskStatus, Plan, ServiceRequest, ServiceResponse, ServiceStatus, ServiceEvent, ServiceEventType
from ada_vnext.persistence.store import SQLitePersistenceStore, SCHEMA_VERSION

class TestVNextPersistence(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test_vnext.db")
        self.store = SQLitePersistenceStore(self.db_path)

    def tearDown(self):
        self.store.close()

    def test_save_and_load_project_and_tasks(self):
        proj = Project("Persist Proj", workspace=self.temp_dir)
        t1 = proj.add_task("Task 1", priority="HIGH")
        t2 = proj.add_task("Task 2", priority="NORMAL")
        t2.add_dependency(t1.task_id)

        self.store.save_project(proj)
        reloaded = self.store.load_project(proj.project_id)

        self.assertIsNotNone(reloaded)
        self.assertEqual(reloaded.name, proj.name)
        self.assertEqual(len(reloaded.tasks), 2)
        r_t2 = reloaded.get_task(t2.task_id)
        self.assertIn(t1.task_id, r_t2.dependencies)

    def test_interrupted_requests_recovery_on_restart(self):
        req = ServiceRequest.create("Unfinished objective", workspace=self.temp_dir, request_id="req-interrupted-1")
        self.store.save_request(req)
        self.store.update_request_status(req.request_id, ServiceStatus.RUNNING)

        # Simulate restart recovery
        recovered_count = self.store.recover_interrupted_requests()
        self.assertEqual(recovered_count, 1)

        res = self.store.load_response("req-interrupted-1")
        self.assertIsNotNone(res)
        self.assertEqual(res.status, ServiceStatus.CANCELLED)
        self.assertFalse(res.success)

if __name__ == "__main__":
    unittest.main()
