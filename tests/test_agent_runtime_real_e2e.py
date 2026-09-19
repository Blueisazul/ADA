"""
Real E2E test with local Ollama / Qwen3 for ADA 0.4 Phase 2 (Agent + Runtime Separation).
Executes on an isolated temporary workspace outside the repository.
"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
import urllib.request

from ada.application import build_application
from ada.agent.loop import AgentLoop
from ada.runtime import LocalRuntime, AgentAction, RuntimeObservation


class TestAgentRuntimeRealE2E(unittest.TestCase):
    """Real E2E integration test using local Ollama if available."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_real_ollama_qwen3_tool_execution_flow(self):
        """Real E2E tool calling traversal: Agent -> Action -> Runtime -> Tool -> Observation -> Agent."""
        # 1. Infrastructure availability check
        try:
            req = urllib.request.Request("http://localhost:11434/api/tags")
            with urllib.request.urlopen(req, timeout=2.0) as res:
                if res.status != 200:
                    self.skipTest("OLLAMA_UNAVAILABLE: Ollama HTTP status error")
        except Exception as ex:
            self.skipTest(f"OLLAMA_UNAVAILABLE: {ex}")

        # 2. Setup isolated target file in external temporary workspace
        target_file = self.workspace / "sample.txt"
        target_file.write_text("Hello World", encoding="utf-8")

        os.environ["ADA_PROVIDER"] = "ollama"
        os.environ["ADA_MODEL"] = "qwen3:8b"

        # 3. Build application stack
        loop, ws = build_application(workspace_override=self.workspace, approval_callback=lambda _: True)
        self.assertEqual(ws, self.workspace)
        self.assertIsInstance(loop.runtime, LocalRuntime)

        # Track actions executed through Dispatcher / Runtime
        executed_actions = []
        original_dispatch = loop.dispatcher.dispatch

        def tracking_dispatch(name, arguments, **kwargs):
            executed_actions.append(AgentAction.create(tool_name=name, arguments=arguments))
            return original_dispatch(name, arguments, **kwargs)

        loop.dispatcher.dispatch = tracking_dispatch
        loop.runtime.execute_action = lambda action, cancellation_signal=None: loop.dispatcher.dispatch(
            action.tool_name, action.arguments, cancellation_signal=cancellation_signal, return_observation=True, action_id=action.action_id
        )

        # 4. Run real prompt against Qwen3 8B
        objective = "Call read_files for sample.txt then use apply_patch to change 'Hello World' to 'Hello ADA 0.4' in sample.txt."
        result = loop.run(objective)

        # 5. Assertions
        self.assertIsNotNone(result)
        self.assertGreater(len(executed_actions), 0)

        # Confirm actions were executed cleanly through LocalRuntime
        for act in executed_actions:
            self.assertIsInstance(act, AgentAction)
            self.assertIn(act.tool_name, ("read_files", "apply_patch", "list_files", "search", "shell", "run_tests", "git"))

        # Confirm target file in temporary workspace was updated
        updated_content = target_file.read_text(encoding="utf-8")
        self.assertIn("ADA 0.4", updated_content)


if __name__ == "__main__":
    unittest.main()
