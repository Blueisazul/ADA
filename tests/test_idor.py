"""
IDOR (Insecure Direct Object Reference) Prevention Tests (Phase 12.5)
Verifies that User A cannot access, stream, read, or cancel requests owned by User B.
"""

import unittest
import tempfile
import shutil
from ada.service.runtime import ADAServiceRuntime
from ada.transport.http import HTTPTransportAdapter
from ada.security.auth import DevelopmentAuthenticationProvider
from ada.security.authorization import AuthorizationPolicy

class TestIDORPrevention(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_idor_test_")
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

    def test_user_a_cannot_access_user_b_request(self):
        headers_b = {"Authorization": "Bearer dev-token-b"}
        headers_a = {"Authorization": "Bearer dev-token-a"}

        # 1. User B submits request B
        payload_b = {"objective": "User B request", "workspace": self.temp_dir, "request_id": "req-user-b-1"}
        res_b = self.adapter.route_request("POST", "/requests", body=payload_b, headers=headers_b)
        self.assertEqual(res_b.status_code, 202)

        # 2. User A attempts GET /requests/req-user-b-1 -> 404 (IDOR prevented)
        res_get = self.adapter.route_request("GET", "/requests/req-user-b-1", headers=headers_a)
        self.assertEqual(res_get.status_code, 404)

        # 3. User A attempts GET /requests/req-user-b-1/events -> 404
        res_events = self.adapter.route_request("GET", "/requests/req-user-b-1/events", headers=headers_a)
        self.assertEqual(res_events.status_code, 404)

        # 4. User A attempts GET /requests/req-user-b-1/events/stream -> 404
        res_stream = self.adapter.route_request("GET", "/requests/req-user-b-1/events/stream", headers=headers_a)
        self.assertEqual(res_stream.status_code, 404)

        # 5. User A attempts GET /requests/req-user-b-1/result -> 404
        res_res = self.adapter.route_request("GET", "/requests/req-user-b-1/result", headers=headers_a)
        self.assertEqual(res_res.status_code, 404)

        # 6. User A attempts POST /requests/req-user-b-1/cancel -> 404
        res_cancel = self.adapter.route_request("POST", "/requests/req-user-b-1/cancel", headers=headers_a)
        self.assertEqual(res_cancel.status_code, 404)

        # 7. User B accesses request B -> 200 (Success for owner)
        res_owner_get = self.adapter.route_request("GET", "/requests/req-user-b-1", headers=headers_b)
        self.assertEqual(res_owner_get.status_code, 200)

if __name__ == "__main__":
    unittest.main()
