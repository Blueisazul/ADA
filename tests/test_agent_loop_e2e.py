#type: ignore
""",
E2E Integration Test for ADA 0.3 AgentLoop Engine (Phase 19).
Executes real process containment under Win32JobManager / AppContainer Sandbox.
"""

import os, sys, platform, tempfile, unittest
from pathlib import Path

from ada.core.agent_loop import (
    AgentLoop,
    AgentLoopState,
    AgentDecision,
    AgentDecisionType,
    FileModificationRequest,
    DeterministicReasoner,
)
from ada.execution.sandbox import TaskExecutor, CommandSpec
from ada.verification.engine import VerificationEngine, VerificationResult, VerificationStatus


@unittest.skipUnless(platform.system() == "Windows", "AppContainer & Job Object E2E tests require Windows OS")
class TestAgentLoopE2E(unittest.TestCase):
    """End-to-End integration test for governed AgentLoop with OS-level confinement."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.ws = Path(self.temp_dir.name).resolve()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_e2e_real_sandbox_repair_flow(self) -> None:
        """
        Real E2E Flow:
        1. Write broken python script and test in workspace.
        2. Run AgentLoop with real TaskExecutor (Win32JobManager & AppContainerSandbox).
        3. Real python test fails.
        4. Reasoner diagnoses failure and proposes FileModificationRequest.
        5. PathPolicy validates modification. File is modified.
        6. AgentLoop re-runs test under real TaskExecutor.
        7. Test passes, VerificationEngine passes -> AgentLoopState.COMPLETED.
        """
        calc_code = """
def multiply(a, b):
    return a + b
"""
        test_code = """
import unittest
from calculator import multiply

class TestCalc(unittest.TestCase):
    def test_multiply (self):
        self.assertEqual(multiply(3, 4), 12)

if __name__ == '__main__':
    unittest.main()
"""
        (self.ws / "calculator.py").write_text(calc_code.strip(), encoding="utf-8")
        (self.ws / "test_calculator.py").write_text(test_code.strip(), encoding="utf-8")

        mod_req = FileModificationRequest(
            path=Path("calculator.py"),
            target_content="return a + b",
            replacement_content="return a * b",
            reason="Correct multiply function to use multiplication operator",
        )
        reasoner = DeterministicReasoner(repair_rules={"AssertionError": mod_req})

        executor = TaskExecutor()

        loop = AgentLoop(
            workspace=self.ws,
            task_executor=executor,
            reasoner=reasoner,
            max_iterations=4,
        )

        py_exe = sys.executable
        state, history = loop.run(
            objective="Fix failing test_multiply in calculator.py",
            initial_command=[py_exe, "-B", "test_calculator.py"],
        )

        self.assertEqual(state, AgentLoopState.COMPLETED)
        self.assertGreaterEqual(len(history), 2)
        self.assertEqual(history[0].execution_success, False)
        self.assertEqual(history[-1].execution_success, True)
        self.assertEqual(history[-1].state, AgentLoopState.COMPLETED)

        repaired_content = (self.ws / "calculator.py").read_text(encoding="utf-8")
        self.assertIn("return a * b", repaired_content)


if __name__ == '__main__':
    unittest.main()
