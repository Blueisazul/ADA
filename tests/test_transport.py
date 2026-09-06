"""
Unit tests for TransportAdapter & HTTPTransportAdapter (Phase 12.3)
"""

import unittest
import tempfile
import shutil
import time
from ada.service.contract import ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.runtime import ADAServiceRuntime
from ada.transport.base import TransportAdapter, TransportRequest
from ada.transport.http import HTTPTransportAdapter
from ada.transport.errors import TransportError, TransportErrorCode

class TestTransportAdapter(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_transport_test_")
        self.runtime = ADAServiceRuntime(max_workers=2)
        self.adapter = HTTPTransportAdapter(self.runtime)

    def tearDown(self):
        self.runtime.shutdown(wait=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_post_submit_and_get_status(self):
        payload = {
            "objective": "Transport Submit Test",
            "workspace": self.temp_dir,
            "request_id": "req-trans-1"
        }
        res_submit = self.adapter.route_request("POST", "/requests", body=payload)
        self.assertEqual(res_submit.status_code, 202)
        self.assertEqual(res_submit.body["request_id"], "req-trans-1")
        self.assertIn(res_submit.body["status"], (ServiceStatus.ACCEPTED.value, ServiceStatus.RUNNING.value))

        # GET status
        res_status = self.adapter.route_request("GET", "/requests/req-trans-1")
        self.assertEqual(res_status.status_code, 200)
        self.assertEqual(res_status.body["request_id"], "req-trans-1")

    def test_get_events_and_result(self):
        payload = {
            "objective": "Transport Events Test",
            "workspace": self.temp_dir,
            "request_id": "req-trans-2"
        }
        self.adapter.route_request("POST", "/requests", body=payload)

        # Wait for execution
        start = time.time()
        while self.runtime.get_status("req-trans-2") not in (ServiceStatus.COMPLETED, ServiceStatus.FAILED) and (time.time() - start) < 5:
            time.sleep(0.05)

        # GET events
        res_events = self.adapter.route_request("GET", "/requests/req-trans-2/events")
        self.assertEqual(res_events.status_code, 200)
        self.assertGreater(res_events.body["count"], 0)

        # GET result
        res_result = self.adapter.route_request("GET", "/requests/req-trans-2/result")
        self.assertEqual(res_result.status_code, 200)
        self.assertEqual(res_result.body["status"], ServiceStatus.COMPLETED.value)

    def test_cancel_endpoint(self):
        payload = {
            "objective": "Cancel Test Task",
            "workspace": self.temp_dir,
            "request_id": "req-trans-cancel"
        }
        self.adapter.route_request("POST", "/requests", body=payload)

        res_cancel = self.adapter.route_request("POST", "/requests/req-trans-cancel/cancel")
        self.assertEqual(res_cancel.status_code, 200)
        self.assertTrue(res_cancel.body["cancelled"])

    def test_nonexistent_request_not_found(self):
        res = self.adapter.route_request("GET", "/requests/nonexistent")
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.body["error"]["code"], TransportErrorCode.REQUEST_NOT_FOUND)

if __name__ == "__main__":
    unittest.main()
