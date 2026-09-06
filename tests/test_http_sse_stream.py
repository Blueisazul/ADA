"""
Unit tests for HTTP SSE Stream Endpoint (Phase 12.4)
"""

import unittest
import tempfile
import shutil
import time
from ada.service.contract import ServiceRequest, ServiceStatus
from ada.service.runtime import ADAServiceRuntime
from ada.transport.http import HTTPTransportAdapter

class TestHTTPSSEServerStream(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_sse_test_")
        self.runtime = ADAServiceRuntime(max_workers=2)
        self.adapter = HTTPTransportAdapter(self.runtime)

    def tearDown(self):
        self.runtime.shutdown(wait=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_sse_endpoint_routing(self):
        payload = {"objective": "SSE Endpoint Test", "workspace": self.temp_dir, "request_id": "req-sse-endpoint"}
        self.adapter.route_request("POST", "/requests", body=payload)

        # Wait for execution
        start = time.time()
        while self.runtime.get_status("req-sse-endpoint") not in (ServiceStatus.COMPLETED, ServiceStatus.FAILED) and (time.time() - start) < 5:
            time.sleep(0.05)

        # Route GET /requests/req-sse-endpoint/events/stream
        res = self.adapter.route_request("GET", "/requests/req-sse-endpoint/events/stream")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["Content-Type"], "text/event-stream")
        self.assertIn("event: service_event", res.body)
        self.assertIn("id: 1", res.body)

if __name__ == "__main__":
    unittest.main()
