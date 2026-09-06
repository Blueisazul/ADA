"""
Unit tests for ADA Authentication Module (Phase 12.5)
"""

import unittest
from ada.security.auth import (
    Principal,
    AuthenticationStatus,
    AuthenticationResult,
    DevelopmentAuthenticationProvider,
)

class TestAuthentication(unittest.TestCase):

    def test_principal_immutability_and_serialization(self):
        p = Principal(principal_id="user-123", auth_method="bearer", is_admin=False)
        self.assertEqual(p.principal_id, "user-123")
        self.assertEqual(p.auth_method, "bearer")
        self.assertFalse(p.is_admin)

        d = p.to_dict()
        self.assertEqual(d["principal_id"], "user-123")
        self.assertNotIn("secret", d)
        self.assertNotIn("token", d)

    def test_principal_empty_id_raises_value_error(self):
        with self.assertRaises(ValueError):
            Principal(principal_id="")

    def test_development_provider_valid_tokens(self):
        provider = DevelopmentAuthenticationProvider(allow_anonymous=False)
        res_a = provider.authenticate({"authorization": "Bearer dev-token-a"})
        self.assertEqual(res_a.status, AuthenticationStatus.AUTHENTICATED)
        self.assertIsNotNone(res_a.principal)
        self.assertEqual(res_a.principal.principal_id, "user-a")

        res_admin = provider.authenticate({"token": "dev-token-admin"})
        self.assertEqual(res_admin.status, AuthenticationStatus.AUTHENTICATED)
        self.assertTrue(res_admin.principal.is_admin)

    def test_development_provider_invalid_tokens(self):
        provider = DevelopmentAuthenticationProvider(allow_anonymous=False)
        res_inv = provider.authenticate({"authorization": "Bearer invalid-secret"})
        self.assertEqual(res_inv.status, AuthenticationStatus.INVALID_CREDENTIALS)
        self.assertIsNone(res_inv.principal)

    def test_development_provider_missing_credentials(self):
        provider = DevelopmentAuthenticationProvider(allow_anonymous=False)
        res_missing = provider.authenticate({})
        self.assertEqual(res_missing.status, AuthenticationStatus.UNAUTHENTICATED)
        self.assertIsNone(res_missing.principal)

    def test_development_provider_allow_anonymous(self):
        provider = DevelopmentAuthenticationProvider(allow_anonymous=True)
        res_anon = provider.authenticate({})
        self.assertEqual(res_anon.status, AuthenticationStatus.AUTHENTICATED)
        self.assertEqual(res_anon.principal.principal_id, "dev-user")

if __name__ == "__main__":
    unittest.main()
