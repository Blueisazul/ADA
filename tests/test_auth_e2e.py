"""
End-to-End Integration Test for Authentication & Authorization (Phase 12.5)
Verifies full flow:
Client A (Authenticated) -> HTTP Adapter -> Service Runtime -> ADA Core -> Execution -> Result
Client B -> Access Denied
"""

import unittest
import tempfile
import shutil
import time
from ada.service.runtime import ADAServiceRuntime
from ada.transport.http import HTTPTransportAdapter
from ada.transport.client import HTTPTransportClient
from ada.security.auth import DevelopmentAuthenticationProvider
from ada.security.authorization import AuthorizationPolicy

class TestAuthE2EIntegration(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_auth_e2e_")
        self.runtime = ADAServiceRuntime(max_workers=2)
        self.auth_provider = DevelopmentAuthenticationProvider(allow_anonymous=False)
        self.policy = AuthorizationPolicy(allow_anonymous_create=False)
        self.adapter = HTTPTransportAdapter(
            self.runtime,
            auth_provider=self.auth_provider,
            authz_policy=self.policy,
        )

    def tearDown(self):
        self.runtime.shutdown(wait=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_full_authenticated_e2e_flow(self):
        # Client A with dev-token-a
        client_a = HTTPTransportClient("http://127.0.0.1:8000", credential="dev-token-a")
        # Client B with dev-token-b
        client_b = HTTPTransportClient("http://127.0.0.1:8000", credential="dev-token-b")

        def mock_send_a(method, path, payload=None):
            headers = {"Authorization": f"Bearer {client_a.credential}"}
            res = self.adapter.route_request(method, path, body=payload, headers=headers)
            return res.body

        def mock_send_b(method, path, payload=None):
            headers = {"Authorization": f"Bearer {client_b.credential}"}
            res = self.adapter.route_request(method, path, body=payload, headers=headers)
            return res.body

        client_a._send = mock_send_a
        client_b._send = mock_send_b

        # 1. Client A submits request
        res_submit = client_a.submit("Build auth e2e project", self.temp_dir, request_id="req-auth-e2e-1")
        self.assertIn("request_id", res_submit)

        # 2. Client A reads events and status -> Success
        events_a = list(client_a.stream_events("req-auth-e2e-1"))
        self.assertGreater(len(events_a), 0)

        # 3. Client B attempts to read status of req-auth-e2e-1 -> Denied (404 error response)
        status_b = client_b.get_status("req-auth-e2e-1")
        self.assertIn("error", status_b)
        self.assertEqual(status_b["error"]["code"], "REQUEST_NOT_FOUND")

if __name__ == "__main__":
    unittest.main()
