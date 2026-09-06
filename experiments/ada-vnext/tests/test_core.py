"""
ADA vNext — Core Domain Models Unit Tests
"""

import unittest
from ada_vnext.core.models import Project, Task, Plan, TaskStatus, TaskPriority, ProjectStatus, ServiceRequest, ServiceResponse, ServiceStatus

class TestVNextCore(unittest.TestCase):
    def test_project_task_lifecycle_and_cycle_detection(self):
        proj = Project("Test Project", workspace=".")
        t1 = proj.add_task("Task 1", priority="HIGH")
        t2 = proj.add_task("Task 2", priority="NORMAL")

        t1.set_status("RUNNING")
        self.assertEqual(t1.status, TaskStatus.RUNNING)

        proj.add_task_dependency(t2.task_id, t1.task_id)
        self.assertIn(t1.task_id, t2.dependencies)

        # Cycle detection
        with self.assertRaises(ValueError):
            proj.add_task_dependency(t1.task_id, t2.task_id)

    def test_project_serialization(self):
        proj = Project("Test Serial", workspace=".", description="Desc")
        t1 = proj.add_task("Task A")
        c1 = proj.add_component("Backend", "BACKEND", "src/backend")

        d = proj.to_dict()
        reloaded = Project.from_dict(d)
        self.assertEqual(reloaded.project_id, proj.project_id)
        self.assertEqual(len(reloaded.tasks), 1)
        self.assertEqual(len(reloaded.components), 1)

    def test_service_request_response(self):
        req = ServiceRequest.create("Build API", workspace=".")
        self.assertTrue(req.request_id.startswith("req_"))

        resp = ServiceResponse(
            request_id=req.request_id,
            project_id="proj_1",
            status=ServiceStatus.COMPLETED,
            success=True,
            objective=req.objective,
            summary="Success",
        )
        self.assertEqual(resp.status, ServiceStatus.COMPLETED)
        self.assertTrue(resp.success)

if __name__ == "__main__":
    unittest.main()
