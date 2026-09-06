"""
End-to-End Integration Tests for ADA Developer CLI Interface (Phase 12.7)
CLI -> Transport Client -> ADAServiceRuntime -> ADAService -> Core -> Result
"""

import unittest
import os
import sys
import tempfile
import shutil
import io
import time
from unittest.mock import patch

from ada.interface.cli import main, EXIT_SUCCESS, EXIT_CANCELLED
from ada.service.runtime import ADAServiceRuntime


class TestCLIE2EIntegration(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_cli_e2e_")
        self.workspace = os.path.join(self.temp_dir, "workspace")
        os.makedirs(self.workspace, exist_ok=True)
        self.runtime = ADAServiceRuntime()

    def tearDown(self):
        if hasattr(self, "runtime") and self.runtime:
            self.runtime.shutdown()
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_e2e_run_command_successful_execution(self):
        buf = io.StringIO()
        from ada.transport.client import DirectTransportClient
        client = DirectTransportClient(runtime=self.runtime, credential="dev-token-a")

        with patch("sys.stdout", buf), patch("ada.interface.cli.create_cli_client", return_value=client):
            code = main([
                "run",
                "Create a simple file hello.py",
                "-w", self.workspace,
                "--request-id", "req-cli-e2e-1"
            ])

        output = buf.getvalue()
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("ADA Agent Execution", output)
        self.assertIn("req-cli-e2e-1", output)
        self.assertIn("Final Status: COMPLETED", output)

        for _ in range(50):
            st = client.get_status('req-cli-e2e-1')
            if st.get('status') in ('COMPLETED', 'FAILED', 'CANCELLED', 'BLOCKED'):
                break
            time.sleep(0.1)
        buf_status = io.StringIO()
        with patch("sys.stdout", buf_status), patch("ada.interface.cli.create_cli_client", return_value=client):
            st_code = main(["status", "req-cli-e2e-1"])
        self.assertEqual(st_code, EXIT_SUCCESS)
        self.assertIn("Status:                 COMPLETED", buf_status.getvalue())

    def test_e2e_cancel_command(self):
        from ada.transport.client import DirectTransportClient
        client = DirectTransportClient(runtime=self.runtime, credential="dev-token-a")

        sub_res = client.submit(
            objective="Long running process for cancellation test",
            workspace=self.workspace,
            request_id="req-cli-cancel-1"
        )
        self.assertEqual(sub_res.get("status"), "ACCEPTED")

        buf_cancel = io.StringIO()
        with patch("sys.stdout", buf_cancel), patch("ada.interface.cli.create_cli_client", return_value=client):
            c_code = main(["cancel", "req-cli-cancel-1"])
        self.assertEqual(c_code, EXIT_SUCCESS)

        for _ in range(50):
            st = client.get_status("req-cli-cancel-1")
            if st.get("status") in ("CANCELLED", "FAILED", "COMPLETED", "BLOCKED"):
                break
            time.sleep(0.1)

        st = client.get_status("req-cli-cancel-1")
        self.assertEqual(st.get("status"), "CANCELLED")


if __name__ == "__main__":
    unittest.main()


