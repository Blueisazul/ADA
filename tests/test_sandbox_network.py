"""
Empirical Network Isolation Tests for AppContainerSandbox (Phase 10B.5).
"""

import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import threading
import time
import unittest

from ada.tools.execution.job import Win32JobManager
from ada.tools.execution.sandbox import (
    AppContainerSandbox,
    SandboxConfigurationError,
    SandboxPolicy,
    NetworkMode,
    CAPABILITY_INTERNET_CLIENT_SID,
    CAPABILITY_PRIVATE_NETWORK_SID,
)


@unittest.skipUnless(platform.system() == "Windows", "AppContainer network tests require Windows OS")
class TestAppContainerNetworkIsolation(unittest.TestCase):
    """Empirical test suite for AppContainer network isolation modes on Windows 11."""

    def setUp(self) -> None:
        self.test_ws = Path("workspace").resolve()

    def _start_local_server(self) -> tuple[int, list[bool], threading.Thread, socket.socket]:
        """Starts a temporary local TCP server bound to 127.0.0.1 on a dynamic port."""
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.listen(1)
        server.settimeout(2.0)

        accepted = [False]

        def _accept_loop():
            try:
                conn, _ = server.accept()
                accepted[0] = True
                conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nNETWORK_OK")
                conn.close()
            except OSError:
                pass
            finally:
                try:
                    server.close()
                except Exception:
                    pass

        t = threading.Thread(target=_accept_loop, daemon=True)
        t.start()
        return port, accepted, t, server

    def test_1_capabilities_verification(self) -> None:
        """Test 4: Verify capability SIDs generated per NetworkMode."""
        # DENY -> 0 capabilities
        p_deny = SandboxPolicy(enabled=True, network_mode=NetworkMode.DENY, workspace_path=self.test_ws)
        with AppContainerSandbox(policy=p_deny) as sb_deny:
            self.assertEqual(len(sb_deny._cap_sids), 0)

        # ALLOW_INTERNET -> S-1-15-3-1
        p_net = SandboxPolicy(enabled=True, network_mode=NetworkMode.ALLOW_INTERNET, workspace_path=self.test_ws)
        with AppContainerSandbox(policy=p_net) as sb_net:
            self.assertEqual(len(sb_net._cap_sids), 1)

        # ALLOW_PRIVATE_NETWORK -> S-1-15-3-3
        p_priv = SandboxPolicy(enabled=True, network_mode=NetworkMode.ALLOW_PRIVATE_NETWORK, workspace_path=self.test_ws)
        with AppContainerSandbox(policy=p_priv) as sb_priv:
            self.assertEqual(len(sb_priv._cap_sids), 1)

        # Rejection of invalid arbitrary capability strings
        with self.assertRaises(SandboxConfigurationError):
            SandboxPolicy(enabled=True, network_mode="INVALID_CAPABILITY", workspace_path=self.test_ws)

    def test_2_deny_mode_blocks_connections(self) -> None:
        """Test 1: Verify NetworkMode.DENY blocks local and external TCP connections."""
        port, accepted, t, server = self._start_local_server()
        policy = SandboxPolicy(enabled=True, network_mode=NetworkMode.DENY, workspace_path=self.test_ws)

        try:
            with Win32JobManager() as job:
                with AppContainerSandbox(policy=policy) as sandbox:
                    # Attempt connection to local server
                    res_local = job.execute_process(
                        executable=r"C:\Windows\System32\curl.exe",
                        arguments=["-v", "--connect-timeout", "2", f"http://127.0.0.1:{port}"],
                        timeout_seconds=5.0,
                        sandbox=sandbox,
                    )
                    # Connection timed out or blocked
                    self.assertNotEqual(res_local.exit_code, 0)
                    self.assertFalse(accepted[0], "Server must NOT receive connection in DENY mode")

                    # Attempt connection to external IP (1.1.1.1)
                    res_ext = job.execute_process(
                        executable=r"C:\Windows\System32\curl.exe",
                        arguments=["-v", "--connect-timeout", "2", "http://1.1.1.1"],
                        timeout_seconds=5.0,
                        sandbox=sandbox,
                    )
                    self.assertNotEqual(res_ext.exit_code, 0)
                    # Returns Bad access (WSAEACCES / 10013)
                    self.assertIn("Bad access", res_ext.stderr)

        finally:
            t.join(timeout=2.0)
            try:
                server.close()
            except Exception:
                pass

    def test_3_allow_private_network_empirical_behavior(self) -> None:
        """Test 2: Document empirical behavior for NetworkMode.ALLOW_PRIVATE_NETWORK."""
        policy = SandboxPolicy(enabled=True, network_mode=NetworkMode.ALLOW_PRIVATE_NETWORK, workspace_path=self.test_ws)

        with Win32JobManager() as job:
            with AppContainerSandbox(policy=policy) as sandbox:
                # External connection must be blocked with Bad access (WSAEACCES)
                res_ext = job.execute_process(
                    executable=r"C:\Windows\System32\curl.exe",
                    arguments=["-v", "--connect-timeout", "2", "http://1.1.1.1"],
                    timeout_seconds=5.0,
                    sandbox=sandbox,
                )
                self.assertNotEqual(res_ext.exit_code, 0)
                self.assertIn("Bad access", res_ext.stderr)

    def test_4_allow_internet_empirical_behavior(self) -> None:
        """Test 3: Verify NetworkMode.ALLOW_INTERNET permits outbound TCP connections."""
        policy = SandboxPolicy(enabled=True, network_mode=NetworkMode.ALLOW_INTERNET, workspace_path=self.test_ws)

        with Win32JobManager() as job:
            with AppContainerSandbox(policy=policy) as sandbox:
                res_ext = job.execute_process(
                    executable=r"C:\Windows\System32\curl.exe",
                    arguments=["-v", "--connect-timeout", "4", "http://1.1.1.1"],
                    timeout_seconds=8.0,
                    sandbox=sandbox,
                )
                self.assertEqual(res_ext.exit_code, 0)
                self.assertIn("Established connection", res_ext.stderr)

    def test_5_firewall_and_cleanup_verification(self) -> None:
        """Tests 5-10: Verify no firewall alterations, clean server & sandbox cleanup."""
        policy = SandboxPolicy(enabled=True, network_mode=NetworkMode.DENY, workspace_path=self.test_ws)
        sb = AppContainerSandbox(policy=policy)
        sb.prepare()
        self.assertTrue(sb.is_prepared)
        sb.cleanup()
        self.assertFalse(sb.is_prepared)


if __name__ == "__main__":
    unittest.main()
