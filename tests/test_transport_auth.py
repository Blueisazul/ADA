"""
Unit tests for Transport Auth & Authz Integration (Phase 12.5)
"""

import unittest
import tempfile
import shutil
from ada.service.runtime import ADAServiceRuntime
from ada.transport.http import HTTPTransportAdapter
from ada.security.auth import DevelopmentAuthenticationProvider, Principal
from ada.security.authorization import AuthorizationPolicy

class TestTransportAuth(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_transport_auth_")
        self.runtime = ADAServiceRuntime(max_workers=2)
        self.strict_auth_provider = DevelopmentAuthenticationProvider(allow_anonymous=False)
        self.policy = AuthorizationPolicy(allow_anonymous_create=False)
        self.adapter = HTTPTransportAdapter(
            self.runtime,
            auth_provider=self.strict_auth_provider,
            authz_policy=self.policy,
        )

    def tearDown(self):
        self.runtime.shutdown(wait=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_unauthenticated_request_rejected(self):
        payload = {"objective": "Test Auth", "workspace": self.temp_dir}
        res = self.adapter.route_request("POST", "/requests", body=payload, headers={})
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.body["error"]["code"], "UNAUTHORIZED")

    def test_invalid_token_rejected(self):
        payload = {"objective": "Test Auth", "workspace": self.temp_dir}
        res = self.adapter.route_request(
            "POST", "/requests", body=payload, headers={"Authorization": "Bearer invalid-token"}
        )
        self.assertEqual(res.status_code, 401)

    def test_valid_dev_token_accepted(self):
        payload = {"objective": "Test Auth", "workspace": self.temp_dir}
        res = self.adapter.route_request(
            "POST", "/requests", body=payload, headers={"Authorization": "Bearer dev-token-a"}
        )
        self.assertEqual(res.status_code, 202)
        self.assertIn("request_id", res.body)

if __name__ == "__main__":
    unittest.main()
