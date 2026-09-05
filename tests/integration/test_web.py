import os
import unittest

from ada.security.network_policy import NetworkPolicy
from ada.tools.web.fetch import ControlledWebTool


@unittest.skipUnless(os.getenv("ADA_RUN_WEB_INTEGRATION") == "1", "Set ADA_RUN_WEB_INTEGRATION=1 to run Internet integration tests")
class WebIntegrationTests(unittest.TestCase):
    def test_example_domain_fetch(self):
        result = ControlledWebTool(NetworkPolicy(allowed_domains=("example.com",))).fetch("https://example.com", "stable connectivity check")
        self.assertEqual(result.status, 200)
        self.assertIn("Example Domain", result.content)