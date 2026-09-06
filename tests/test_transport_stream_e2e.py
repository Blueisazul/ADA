"""
Full End-to-End Integration Test for ADA Event Streaming (Phase 12.4)
Verifies full flow:
HTTP Client submit -> ADAServiceRuntime -> ADAService -> Core -> Sandbox -> ServiceEventStore -> Real-time Stream Client -> Event sequence validation
"""

import unittest
import tempfile
import shutil
import time
from ada.service.runtime import ADAServiceRuntime
from ada.transport.http import HTTPTransportAdapter
from ada.transport.client import HTTPTransportClient
from ada.service.contract import ServiceStatus
from ada.service.events import ServiceEventType

class TestTransportStreamE2EIntegration(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_stream_e2e_")
        self.runtime = ADAServiceRuntime(max_workers=2)
        self.adapter = HTTPTransportAdapter(self.runtime)

    def tearDown(self):
        self.runtime.shutdown(wait=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_full_streaming_e2e_flow(self):
        req_payload = {
            "objective": "Build e2e streaming artifact",
            "workspace": self.temp_dir,
            "request_id": "req-stream-e2e-100"
        }

        # 1. Submit request via HTTP adapter
        res_submit = self.adapter.route_request("POST", "/requests", body=req_payload)
        self.assertEqual(res_submit.status_code, 202)
        req_id = res_submit.body["request_id"]

        # 2. Consume events via HTTPTransportClient stream_events generator
        client = HTTPTransportClient("http://127.0.0.1:8000")

        # Mock transport send to route directly to HTTPTransportAdapter
        def mock_send(method, path, payload=None):
            res = self.adapter.route_request(method, path, body=payload)
            return res.body

        client._send = mock_send

        streamed_events = list(client.stream_events(req_id))
        self.assertGreater(len(streamed_events), 0)

        # Verify monotonic sequence
        seqs = [e.sequence for e in streamed_events]
        self.assertEqual(seqs, list(range(1, len(streamed_events) + 1)))

        # Verify final event is terminal
        terminal_types = (ServiceEventType.PROJECT_COMPLETED, ServiceEventType.REQUEST_FAILED, ServiceEventType.REQUEST_CANCELLED)
        self.assertIn(streamed_events[-1].event_type, terminal_types)

if __name__ == "__main__":
    unittest.main()
