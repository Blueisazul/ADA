import tempfile
import unittest
from pathlib import Path

from ada.security.command_policy import validate_command
from ada.security.network_policy import NetworkPolicy
from ada.security.permissions import Policy
from ada.security.capabilities import Capability


class SecurityTests(unittest.TestCase):
    def test_command_policy_denies_dangerous_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            policy = Policy(Path(directory), capabilities=frozenset({Capability.EXECUTE_COMMANDS}))
            with self.assertRaises(PermissionError):
                validate_command("shutdown /s", policy)

    def test_network_policy_blocks_private_hosts(self):
        with self.assertRaises(PermissionError):
            NetworkPolicy().validate("http://localhost:8080")
