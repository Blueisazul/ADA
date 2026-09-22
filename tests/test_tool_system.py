# type: ignore
"""
Phase 23/24: Governed Tool System Quarantined Integration Test.
Legacy unit coverage retired from this file is covered by corresponding canonical test suites
(test_tools, test_tool_registry, test_secret_policy, test_sanitizer, test_policy_engine,
test_cancellation_e2e, test_verification).

This file contains the quarantined real E2E Ollama test marked with @pytest.mark.ollama.
"""

from pathlib import Path
import tempfile
import time
from typing import Tuple
import unittest

import pytest

from ada.core.agent_loop import (
    AgentDecision,
    AgentDecisionType,
    AgentIteration,
    AgentLoop,
    AgentLoopState,
)
from ada.core.context import ContextBuilder
from ada.core.llm_client import OllamaClient
from ada.core.models import Project, Task, TaskStatus
from ada.core.qwen_reasoner import QwenAgentReasoner, ReasonerOutputError
from ada.core.cancellation import CancellationSignal
from ada.executor import TaskExecutionResult, TaskExecutor
from ada.verification.engine import (
    FileContainsCheck,
    VerificationEngine,
    VerificationResult,
    VerificationSpec,
    VerificationStatus,
)


@pytest.mark.ollama
class TestToolSystemRealOllama(unittest.TestCase):
    """
    Real E2E Integration Test running local Qwen3 8B via Ollama
    with Governed Tool System active in AppContainerSandbox + Win32JobManager (5 consecutive runs).
    """

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()
        self.executor = TaskExecutor()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _setup_multi_file_project(self) -> Tuple[Path, Path, Path]:
        calc_file = self.workspace / "calculator.py"
        calc_file.write_text(
            "def add(a, b):\n    return a + b\n\ndef divide(a, b):\n    return a / b\n",
            encoding="utf-8",
        )
        helper_file = self.workspace / "helper.py"
        helper_file.write_text(
            "def check_zero(b):\n    return b == 0\n",
            encoding="utf-8",
        )
        test_file = self.workspace / "test_calculator.py"
        test_file.write_text(
            "import sys\nfrom calculator import add, divide\n"
            "assert add(2, 3) == 5, 'add fail'\n"
            "assert divide(10, 2) == 5, 'divide fail'\n"
            "val = divide(10, 0)\n"
            "assert val is None, f'Expected None for divide by zero, got {val}'\n"
            "print('PASS')\n",
            encoding="utf-8",
        )
        return calc_file, helper_file, test_file

    def test_real_qwen_phase23_5_consecutive_runs(self) -> None:
        """Phase 23: Executes 5 consecutive real E2E repairs with Qwen3 8B & Governed Tool System."""
        ollama_client = OllamaClient(endpoint="http://localhost:11434", model="qwen3:8b", timeout=120.0)
        try:
            ollama_client.generate("ping")
        except Exception as ex:
            self.skipTest(f"Local Ollama not available: {ex}")

        results = []
        runs_count = 5

        for run_idx in range(1, runs_count + 1):
            start_time = time.time()
            calc_file, helper_file, test_file = self._setup_multi_file_project()

            context_builder = ContextBuilder(self.workspace, max_files=3)
            reasoner = QwenAgentReasoner(ollama_client, self.workspace, context_builder=context_builder)
            verifier = VerificationEngine()
            loop = AgentLoop(
                self.workspace,
                self.executor,
                reasoner,
                verifier,
                max_iterations=5,
            )

            final_state, history = loop.run(
                "Implement safe division in calculator.py so that divide(a, b) returns None when b == 0",
                ["python", "-B", "test_calculator.py"],
            )
            duration = time.time() - start_time

            calc_text = (self.workspace / "calculator.py").read_text(encoding="utf-8").strip()
            success = (final_state == AgentLoopState.COMPLETED and "return None" in calc_text)
            results.append({
                "run": run_idx,
                "final_state": final_state.value,
                "success": success,
                "iterations": len(history),
                "duration_s": round(duration, 2),
            })
            print(f"[Phase 23 Run {run_idx}/{runs_count}] state={final_state.value} success={success} duration={round(duration, 2)}s iterations={len(history)}")

        successful_runs = sum(1 for r in results if r["success"])
        print(f"\nPhase 23 Real Qwen E2E Results: {successful_runs}/{runs_count} successful governed repairs with Tool System.")
        self.assertEqual(successful_runs, runs_count, f"Expected 5/5 successful runs, got {successful_runs}/5: {results}")


if __name__ == "__main__":
    unittest.main()
