# tests/test_service_contract.py
import tempfile
import unittest
from pathlib import Path

from ada.service.contract import (
    CONTRACT_VERSION,
    ServiceRequest,
    ServiceResponse,
    ServiceStatus,
)


class TestServiceContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.workspace = str(Path(self.tmp).resolve())

    def test_01_valid_request_creation(self):
        req = ServiceRequest.create(
            objective="Build inventory app",
            workspace=self.workspace,
            metadata={"user": "admin"},
            options={"max_concurrency": 4},
        )
        self.assertTrue(req.request_id.startswith("req_"))
        self.assertEqual(req.objective, "Build inventory app")
        self.assertEqual(req.workspace, self.workspace)
        self.assertEqual(req.metadata["user"], "admin")
        self.assertEqual(req.options["max_concurrency"], 4)

    def test_02_empty_objective_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            ServiceRequest.create(objective="", workspace=self.workspace)
        self.assertIn("objective must be a non-empty string", str(ctx.exception))

    def test_03_invalid_or_relative_workspace_rejected(self):
        with self.assertRaises(ValueError):
            ServiceRequest.create(objective="test", workspace="")
        with self.assertRaises(ValueError):
            ServiceRequest.create(objective="test", workspace="relative/path")

    def test_04_invalid_request_id_or_metadata_rejected(self):
        with self.assertRaises(ValueError):
            ServiceRequest(objective="test", workspace=self.workspace, request_id="")
        with self.assertRaises(ValueError):
            ServiceRequest(objective="test", workspace=self.workspace, metadata="invalid")

    def test_05_request_serialization_roundtrip(self):
        req = ServiceRequest.create(
            objective="Test app",
            workspace=self.workspace,
            request_id="req_custom_123",
        )
        data = req.to_dict()
        self.assertEqual(data["contract_version"], CONTRACT_VERSION)
        self.assertEqual(data["request_id"], "req_custom_123")
        restored = ServiceRequest.from_dict(data)
        self.assertEqual(restored.request_id, req.request_id)
        self.assertEqual(restored.workspace, req.workspace)

    def test_06_service_status_parsing(self):
        self.assertEqual(ServiceStatus.from_str("completed"), ServiceStatus.COMPLETED)
        self.assertEqual(ServiceStatus.from_str("RUNNING"), ServiceStatus.RUNNING)
        with self.assertRaises(ValueError):
            ServiceStatus.from_str("UNKNOWN_STATUS")

    def test_07_valid_response_serialization_roundtrip(self):
        resp = ServiceResponse(
            request_id="req_123",
            project_id="prj_456",
            status=ServiceStatus.COMPLETED,
            success=True,
            objective="Build API",
            summary="All tasks passed",
            task_results={"t1": {"exit_code": 0}},
            verification_results={"t1": {"passed": True}},
        )
        data = resp.to_dict()
        self.assertEqual(data["contract_version"], CONTRACT_VERSION)
        self.assertEqual(data["status"], "COMPLETED")
        self.assertTrue(data["success"])

        restored = ServiceResponse.from_dict(data)
        self.assertEqual(restored.request_id, resp.request_id)
        self.assertEqual(restored.status, ServiceStatus.COMPLETED)


if __name__ == "__main__":
    unittest.main()
