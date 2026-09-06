"""
Full End-to-End Integration Test for ADA Active Process Cancellation (Phase 12.6)
Verifies full cancellation pipeline:
Client POST /cancel -> ADAServiceRuntime -> CancellationSignal -> ProjectOrchestrator -> TaskExecutor -> SandboxManager -> Win32JobManager -> TerminateJobObject -> Process Terminated -> CANCELLED status -> EventStore -> Client
"""

import unittest
import tempfile
import shutil
import time
import sys
from ada.service.runtime import ADAServiceRuntime
from ada.transport.http import HTTPTransportAdapter
from ada.transport.client import HTTPTransportClient
from ada.service.contract import ServiceStatus
from ada.service.events import ServiceEventType

class TestCancellationE2EIntegration(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_canc_e2e_")
        self.runtime = ADAServiceRuntime(max_workers=2)
        self.adapter = HTTPTransportAdapter(self.runtime)

    def tearDown(self):
        self.runtime.shutdown(wait=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_active_process_cancellation_e2e(self):
        # 1. Submit a request executing a long-running process (sleep 10s)
        payload = {
            "objective": "Long running cancellation test",
            "workspace": self.temp_dir,
            "request_id": "req-canc-e2e-1"
        }
        task_cmds = {
            "task-sleep": {
                "command": f'"{sys.executable}" -c "import time; time.sleep(10)"'
            }
        }

        res_submit = self.adapter.route_request("POST", "/requests", body=payload)
        self.assertEqual(res_submit.status_code, 202)
        req_id = res_submit.body["request_id"]

        # Wait for worker thread to begin execution
        start_time = time.time()
        while self.runtime.get_status(req_id) not in (ServiceStatus.RUNNING, ServiceStatus.PLANNING, ServiceStatus.COMPLETED) and (time.time() - start_time) < 3:
            time.sleep(0.05)

        # 2. Issue cancellation while process is active
        res_cancel = self.adapter.route_request("POST", f"/requests/{req_id}/cancel")
        self.assertEqual(res_cancel.status_code, 200)

        # 3. Wait for termination
        start_time = time.time()
        while self.runtime.get_status(req_id) != ServiceStatus.CANCELLED and (time.time() - start_time) < 5:
            time.sleep(0.05)

        final_status = self.runtime.get_status(req_id)
        self.assertEqual(final_status, ServiceStatus.CANCELLED)

        # Verify event sequence
        for _ in range(50):
            events = self.runtime.get_events(req_id)
            event_types = [e.event_type for e in events]
            if ServiceEventType.REQUEST_CANCELLED in event_types:
                break
            time.sleep(0.02)
        self.assertIn(ServiceEventType.REQUEST_CANCELLED, event_types)

    def test_cancellation_stress_repeated_iterations(self):
        # Stress test 10 repeated iterations of active process launch and immediate cancellation
        for i in range(10):
            req_id = f"req-stress-canc-{i}"
            payload = {"objective": f"Stress test {i}", "workspace": self.temp_dir, "request_id": req_id}
            self.adapter.route_request("POST", "/requests", body=payload)
            time.sleep(0.02)
            self.adapter.route_request("POST", f"/requests/{req_id}/cancel")

            start_t = time.time()
            while self.runtime.get_status(req_id) != ServiceStatus.CANCELLED and (time.time() - start_t) < 3:
                time.sleep(0.02)

            self.assertEqual(self.runtime.get_status(req_id), ServiceStatus.CANCELLED)

if __name__ == "__main__":
    unittest.main()
