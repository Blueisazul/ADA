"""
Unit tests for AppContainerSandbox abstraction (Phase 10B.3).
"""

import os
from pathlib import Path
import platform
import unittest
from unittest.mock import MagicMock, patch

from ada.tools.execution.sandbox import (
    AppContainerSandbox,
    NetworkMode,
    SandboxConfigurationError,
    SandboxCreationError,
    SandboxError,
    SandboxPolicy,
    SandboxStartupError,
    Win32Bindings,
    EXTENDED_STARTUPINFO_PRESENT,
    STARTUPINFOEXW,
)


@unittest.skipUnless(platform.system() == "Windows", "AppContainerSandbox tests require Windows OS")
class TestSandboxPolicy(unittest.TestCase):
    """Tests for SandboxPolicy validation and configuration."""

    def test_policy_defaults(self) -> None:
        policy = SandboxPolicy()
        self.assertTrue(policy.enabled)
        self.assertEqual(policy.network_mode, NetworkMode.DENY)
        self.assertTrue(policy.workspace_path.is_absolute())

    def test_policy_network_modes(self) -> None:
        p_deny = SandboxPolicy(network_mode="deny")
        self.assertEqual(p_deny.network_mode, NetworkMode.DENY)

        p_net = SandboxPolicy(network_mode="allow_internet")
        self.assertEqual(p_net.network_mode, NetworkMode.ALLOW_INTERNET)

        p_priv = SandboxPolicy(network_mode="allow_private_network")
        self.assertEqual(p_priv.network_mode, NetworkMode.ALLOW_PRIVATE_NETWORK)

        p_enum = SandboxPolicy(network_mode=NetworkMode.ALLOW_INTERNET)
        self.assertEqual(p_enum.network_mode, NetworkMode.ALLOW_INTERNET)

    def test_policy_invalid_network_mode(self) -> None:
        with self.assertRaises(SandboxConfigurationError):
            SandboxPolicy(network_mode="unsupported_mode")

    def test_policy_invalid_workspace_path(self) -> None:
        with self.assertRaises(SandboxConfigurationError):
            SandboxPolicy(workspace_path="")

        # Test workspace_path pointing to a file
        this_file = Path(__file__).resolve()
        with self.assertRaises(SandboxConfigurationError):
            SandboxPolicy(workspace_path=this_file)

        # Test workspace_path pointing to ADA project root
        ada_root = this_file.parents[1]
        with self.assertRaises(SandboxConfigurationError):
            SandboxPolicy(workspace_path=ada_root)

        # Test workspace_path pointing to drive root
        drive_root = Path(this_file.anchor)
        with self.assertRaises(SandboxConfigurationError):
            SandboxPolicy(workspace_path=drive_root)


@unittest.skipUnless(platform.system() == "Windows", "AppContainerSandbox tests require Windows OS")
class TestAppContainerSandboxLifecycle(unittest.TestCase):
    """Tests for AppContainerSandbox lifecycle, SID handling, and startup attributes."""

    def setUp(self) -> None:
        self.test_ws = Path("workspace").resolve()
        self.policy = SandboxPolicy(enabled=True, network_mode="deny", workspace_path=self.test_ws)

    def test_lifecycle_and_sid(self) -> None:
        sb = AppContainerSandbox(policy=self.policy)
        self.assertFalse(sb.is_prepared)
        self.assertIsNone(sb.sid_string)

        try:
            sb.prepare()
            self.assertTrue(sb.is_prepared)
            self.assertIsNotNone(sb.sid_string)
            self.assertTrue(sb.sid_string.startswith("S-1-15-2-"))

            # Test SID derivation consistency
            bindings = Win32Bindings()
            hr, psid_derived = bindings.derive_appcontainer_sid(sb.name)
            self.assertEqual(hr, 0)
            self.assertTrue(bindings.equal_sid(sb._psid, psid_derived))
            bindings.advapi32.FreeSid(psid_derived)

        finally:
            sb.cleanup()
            self.assertFalse(sb.is_prepared)
            self.assertIsNone(sb.sid_string)

    def test_idempotent_cleanup(self) -> None:
        sb = AppContainerSandbox(policy=self.policy)
        sb.prepare()
        self.assertTrue(sb.is_prepared)

        sb.cleanup()
        self.assertFalse(sb.is_prepared)

        # Calling cleanup multiple times should not raise exceptions
        sb.cleanup()
        sb.cleanup()
        self.assertFalse(sb.is_prepared)

    def test_context_manager(self) -> None:
        with AppContainerSandbox(policy=self.policy) as sb:
            self.assertTrue(sb.is_prepared)
            self.assertIsNotNone(sb.sid_string)
        self.assertFalse(sb.is_prepared)

    def test_network_mode_capabilities(self) -> None:
        modes = [NetworkMode.DENY, NetworkMode.ALLOW_INTERNET, NetworkMode.ALLOW_PRIVATE_NETWORK]
        for mode in modes:
            policy = SandboxPolicy(enabled=True, network_mode=mode, workspace_path=self.test_ws)
            with AppContainerSandbox(policy=policy) as sb:
                self.assertTrue(sb.is_prepared)
                if mode == NetworkMode.DENY:
                    self.assertEqual(len(sb._cap_sids), 0)
                else:
                    self.assertEqual(len(sb._cap_sids), 1)

    def test_create_startup_info_ex(self) -> None:
        with AppContainerSandbox(policy=self.policy) as sb:
            with sb.create_startup_info_ex() as (si_ex, creation_flags):
                self.assertEqual(creation_flags & EXTENDED_STARTUPINFO_PRESENT, EXTENDED_STARTUPINFO_PRESENT)
                self.assertEqual(si_ex.StartupInfo.cb, len(bytes(si_ex)))
                self.assertIsNotNone(si_ex.lpAttributeList)

    def test_startup_info_ex_not_prepared_raises(self) -> None:
        sb = AppContainerSandbox(policy=self.policy)
        with self.assertRaises(SandboxStartupError):
            with sb.create_startup_info_ex():
                pass

    def test_creation_failure_cleans_up(self) -> None:
        bindings = Win32Bindings()
        # Mock CreateAppContainerProfile returning HRESULT error (e.g. 0x80070005 E_ACCESSDENIED)
        bindings.userenv.CreateAppContainerProfile = MagicMock(return_value=0x80070005)

        sb = AppContainerSandbox(policy=self.policy, bindings=bindings)
        with self.assertRaises(SandboxCreationError):
            sb.prepare()

        self.assertFalse(sb.is_prepared)

    def test_startup_attribute_update_failure_cleans_up(self) -> None:
        bindings = Win32Bindings()
        bindings.kernel32.UpdateProcThreadAttribute = MagicMock(return_value=False)

        sb = AppContainerSandbox(policy=self.policy, bindings=bindings)
        sb.prepare()
        try:
            with self.assertRaises(SandboxStartupError):
                with sb.create_startup_info_ex():
                    pass
        finally:
            sb.cleanup()


if __name__ == "__main__":
    unittest.main()
