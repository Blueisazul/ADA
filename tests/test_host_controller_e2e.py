"""
Real E2E Integration Test for ADA 0.4 Phase 3: HostController / Host Boundary.
Executes on an isolated temporary workspace outside the repository.
Validates the full traversal: Host -> HostController -> ExecutionRouter -> Core -> Runtime -> Tool -> HostResult.
"""

import os
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path

from ada.core.controller import HostController, HostResult


import pytest


@pytest.mark.ollama
class TestHostControllerE2E(unittest.TestCase):
    """Real E2E test verifying HostController end-to-end integration."""


    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_real_ollama_qwen3_host_controller_e2e_flow(self):
        """Full E2E traversal via HostController using local Ollama if available."""
        # 1. Check local Ollama daemon availability
        try:
            req = urllib.request.Request("http://localhost:11434/api/tags")
            with urllib.request.urlopen(req, timeout=2.0) as res:
                if res.status != 200:
                    self.skipTest("OLLAMA_UNAVAILABLE: Ollama HTTP status error")
        except Exception as ex:
            self.skipTest(f"OLLAMA_UNAVAILABLE: {ex}")

        # 2. Prepare isolated workspace file
        sample_file = self.workspace / "sample.txt"
        sample_file.write_text("Hello Host", encoding="utf-8")

        os.environ["ADA_PROVIDER"] = "ollama"
        os.environ["ADA_MODEL"] = "qwen3:8b"

        # 3. Instantiate HostController for isolated workspace with auto-approval
        controller = HostController(
            workspace_path=self.workspace,
            approval_callback=lambda _: True,
        )

        session_state = controller.start_session()
        self.assertIsNotNone(session_state.session_id)

        # 4. Send action prompt through HostController API
        prompt = "Use apply_patch to change the content in sample.txt from 'Hello Host' to 'Hello HostController'."
        res: HostResult = controller.send_message(
            session_id=session_state.session_id,
            prompt=prompt,
        )

        # 5. Assertions
        self.assertIsInstance(res, HostResult)
        self.assertEqual(res.session_id, session_state.session_id)
        self.assertTrue(res.success)

        # Confirm target file in external temporary workspace was modified
        updated_content = sample_file.read_text(encoding="utf-8")
        self.assertIn("Hello HostController", updated_content)

        controller.close_session(session_state.session_id)


if __name__ == "__main__":
    unittest.main()
