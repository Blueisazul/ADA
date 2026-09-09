# tests/test_service.py
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from ada.service import ADAService
from ada.service.contract import (
    CONTRACT_VERSION,
    ServiceRequest,
    ServiceResponse,
    ServiceStatus,
)
from ada.service.errors import (
    ServiceError,
    ServiceErrorCategory,
    ServiceException,
)
from ada.service.events import (
    InMemoryEventSink,
    ServiceEvent,
    ServiceEventType,
)
from ada.verification import FileExistsCheck, VerificationSpec


class TestADAService(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="ada_service_test_")
        self.workspace = Path(self.test_dir).resolve()
        self.service = ADAService()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_service_error_serialization(self):
        err = ServiceError(
            code="ERR_TEST",
            message="Test error",
            category=ServiceErrorCategory.VALIDATION,
            request_id="req_123",
        )
        data = err.to_dict()
        self.assertEqual(data["code"], "ERR_TEST")
        self.assertEqual(data["category"], "VALIDATION")

        restored = ServiceError.from_dict(data)
        self.assertEqual(restored.code, err.code)

    def test_02_service_handle_full_successful_flow(self):
        """End-to-end test of ADAService handling a valid request."""
        # Create scripts in workspace
        (self.workspace / "make_app.py").write_text(
            f'import os; open(r"{self.workspace / "app.py"}", "w").write("print(\'App\')")'
        )

        req = ServiceRequest.create(
            objective="Create small backend application",
            workspace=self.workspace,
            metadata={"environment": "test"},
            options={"max_concurrency": 2, "fail_fast": True},
        )

        # Prepare task commands and verification specs for deterministic execution
        task_cmds = {
            "task_backend": ["python", "make_app.py"],
        }
        v_specs = {
            "task_backend": VerificationSpec(checks=[FileExistsCheck(relative_path="app.py")]),
        }

        sink = InMemoryEventSink()
        resp = self.service.handle(
            request=req,
            event_sink=sink,
            task_commands=task_cmds,
            verification_specs=v_specs,
        )

        self.assertEqual(resp.status, ServiceStatus.COMPLETED)
        self.assertTrue(resp.success)
        self.assertEqual(resp.request_id, req.request_id)
        self.assertIsNotNone(resp.project_id)

        # Verify event stream
        events = sink.get_events()
        self.assertGreater(len(events), 0)

        # Check monotonic sequence order
        sequences = [e.sequence for e in events]
        self.assertEqual(sequences, list(range(1, len(sequences) + 1)))

        event_types = [e.event_type for e in events]
        self.assertIn(ServiceEventType.REQUEST_ACCEPTED, event_types)
        self.assertIn(ServiceEventType.PLANNING_STARTED, event_types)
        self.assertIn(ServiceEventType.PLAN_CREATED, event_types)
        self.assertIn(ServiceEventType.PROJECT_COMPLETED, event_types)

    def test_03_service_validation_error_handling(self):
        """Invalid request produces ServiceStatus.FAILED with structured ServiceError."""
        sink = InMemoryEventSink()

        # Bypass post_init to force validation failure in handle()
        invalid_req = ServiceRequest.__new__(ServiceRequest)
        object.__setattr__(invalid_req, "request_id", "req_invalid")
        object.__setattr__(invalid_req, "objective", "")
        object.__setattr__(invalid_req, "workspace", "")
        object.__setattr__(invalid_req, "metadata", {})
        object.__setattr__(invalid_req, "options", {})

        resp = self.service.handle(request=invalid_req, event_sink=sink)

        self.assertEqual(resp.status, ServiceStatus.FAILED)
        self.assertFalse(resp.success)
        self.assertEqual(len(resp.errors), 1)
        self.assertEqual(resp.errors[0]["category"], "VALIDATION")

        events = sink.get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, ServiceEventType.REQUEST_FAILED)

    def test_04_no_direct_subprocess_or_exec_in_service(self):
        """Structural test ensuring ADAService contains no subprocess, os.system, or eval/exec."""
        service_dir = Path(r"C:\AI-Agent\ada\service")
        forbidden = ["import subprocess", "subprocess.", "os.system", "shell=True", "CreateProcess", "eval(", "exec("]

        for p in service_dir.glob("*.py"):
            text = p.read_text(encoding="utf-8")
            for f_term in forbidden:
                self.assertNotIn(
                    f_term,
                    text,
                    f"Forbidden pattern '{f_term}' found in service file '{p.name}'",
                )


    def test_fix_3_project_orchestrator_returns_orchestration_result_regression(self):
        """FIX 3 Regression: ProjectOrchestrator.run() returns OrchestrationResult dataclass."""
        from ada.service.runtime import ProjectOrchestrator, OrchestrationResult, OrchestrationStatus
        from ada.executor import TaskExecutor
        from ada.verification import VerificationEngine
        from ada.project import Project
        from ada.planner import Plan

        executor = TaskExecutor()
        verifier = VerificationEngine()
        orch = ProjectOrchestrator(executor=executor, verifier=verifier)

        proj = Project.create(name="RegTestProj", workspace=str(self.workspace))
        t1 = proj.add_task(title="Task 1", description="Check version")
        plan = Plan.create(project_id=proj.project_id, objective="Check version", task_ids=[t1.task_id])

        res = orch.run(project=proj, plan=plan)

        self.assertIsInstance(res, OrchestrationResult)
        self.assertIsInstance(res.status, OrchestrationStatus)
        self.assertIsInstance(res.completed_task_ids, list)
        self.assertIsInstance(res.failed_task_ids, list)
        self.assertIsInstance(res.task_results, dict)
        self.assertIsInstance(res.verification_results, dict)

        # Confirm ADAService handles it without AttributeError
        req = ServiceRequest(
            request_id="req_reg_fix3",
            objective="Regression test objective",
            workspace=str(self.workspace),
        )
        resp = self.service.handle(request=req)
        self.assertIsInstance(resp, ServiceResponse)
        self.assertTrue(resp.success)


if __name__ == "__main__":
    unittest.main()
