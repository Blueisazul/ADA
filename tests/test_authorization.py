"""
Unit tests for ADA Authorization Module (Phase 12.5)
"""

import unittest
from ada.security.auth import Principal
from ada.security.authorization import (
    Action,
    Resource,
    AuthorizationDecisionCode,
    AuthorizationPolicy,
)

class TestAuthorization(unittest.TestCase):

    def setUp(self):
        self.policy = AuthorizationPolicy(allow_anonymous_create=False)
        self.user_a = Principal("user-a")
        self.user_b = Principal("user-b")
        self.admin = Principal("admin-user", is_admin=True)
        self.anonymous = Principal("anonymous")

    def test_unauthenticated_principal_denied(self):
        dec = self.policy.authorize(None, Action.REQUEST_CREATE, Resource.REQUEST)
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, AuthorizationDecisionCode.DENY)

    def test_authenticated_user_request_creation_allowed(self):
        dec = self.policy.authorize(self.user_a, Action.REQUEST_CREATE, Resource.REQUEST)
        self.assertTrue(dec.allowed)
        self.assertEqual(dec.code, AuthorizationDecisionCode.ALLOW)

    def test_resource_ownership_enforcement(self):
        # User A owns request A -> ALLOW
        dec_own = self.policy.authorize(
            self.user_a, Action.REQUEST_READ, Resource.REQUEST, resource_owner_id="user-a"
        )
        self.assertTrue(dec_own.allowed)

        # User B attempts to access request owned by User A -> DENY
        dec_deny = self.policy.authorize(
            self.user_b, Action.REQUEST_READ, Resource.REQUEST, resource_owner_id="user-a"
        )
        self.assertFalse(dec_deny.allowed)
        self.assertEqual(dec_deny.code, AuthorizationDecisionCode.DENY)
        self.assertIn("does not own resource", dec_deny.reason)

    def test_admin_override(self):
        # Admin accesses request owned by User A -> ALLOW
        dec_admin = self.policy.authorize(
            self.admin, Action.REQUEST_CANCEL, Resource.REQUEST, resource_owner_id="user-a"
        )
        self.assertTrue(dec_admin.allowed)
        self.assertIn("Administrative override", dec_admin.reason)

if __name__ == "__main__":
    unittest.main()
