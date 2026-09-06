"""
Full End-to-End Integration Test for ADA Transport Layer (Phase 12.3)
Verifies complete flow:
HTTPTransportAdapter -> ADAServiceRuntime -> ADAService -> Planner -> ProjectOrchestrator -> TaskExecutor -> SandboxManager -> AppContainer + Job Object -> VerificationEngine -> ServiceResponse -> TransportResponse
"""

import unittest
import tempfile
import shutil
import time
from ada.service.runtime import ADAServiceRuntime
from ada.transport.http import HTTPTransportAdapter
from ada.transport.client import HTTPTransportClient
from ada.service.contract import ServiceStatus

class TestTransportE2EIntegration(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_transport_e2e_")
        self.runtime = ADAServiceRuntime(max_workers=2)
        self.adapter = HTTPTransportAdapter(self.runtime)

    def tearDown(self):
        self.runtime.shutdown(wait=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_full_transport_e2e_flow(self):
        req_payload = {
            "objective": "Build e2e transport artifact",
            "workspace": self.temp_dir,
            "request_id": "req-transport-e2e-100"
        }

        # 1. Submit request via HTTP adapter
        res_submit = self.adapter.route_request("POST", "/requests", body=req_payload)
        self.assertEqual(res_submit.status_code, 202)
        req_id = res_submit.body["request_id"]
        self.assertEqual(req_id, "req-transport-e2e-100")

        # 2. Poll GET /requests/{req_id} until completed
        start = time.time()
        res_status = self.adapter.route_request("GET", f"/requests/{req_id}")
        status = res_status.body["status"]
        while status not in (ServiceStatus.COMPLETED.value, ServiceStatus.FAILED.value) and (time.time() - start) < 10:
            time.sleep(0.1)
            res_status = self.adapter.route_request("GET", f"/requests/{req_id}")
            status = res_status.body["status"]

        self.assertEqual(status, ServiceStatus.COMPLETED.value)

        # 3. Query GET /requests/{req_id}/events
        res_events = self.adapter.route_request("GET", f"/requests/{req_id}/events")
        self.assertEqual(res_events.status_code, 200)
        self.assertGreater(res_events.body["count"], 0)

        # 4. Query GET /requests/{req_id}/result
        res_result = self.adapter.route_request("GET", f"/requests/{req_id}/result")
        self.assertEqual(res_result.status_code, 200)
        self.assertEqual(res_result.body["status"], ServiceStatus.COMPLETED.value)
        self.assertIsNotNone(res_result.body["result"]["project_id"])

if __name__ == "__main__":
    unittest.main()
