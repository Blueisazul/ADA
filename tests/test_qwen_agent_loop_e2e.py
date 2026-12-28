# type: ignore
"""
E2E Integration & Confinement Tests for QwenAgentReasoner + AgentLoop (Phase 20).
Covers mock Qwen scenarios, adversarial/hallucination rejections,
cancellation, context feedback, and REAL local Ollama + Qwen3 8B E2E runs
with AppContainerSandbox + Win32JobManager (5 consecutive runs).
"""

import json
from pathlib import Path
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple, Union
import unittest

from ada.core.agent_loop import (
    AgentDecision,
    AgentDecisionType,
    AgentIteration,
    AgentLoop,
    AgentLoopState,
    FileModificationRequest,
)
from ada.core.llm_client import LLMClient, OllamaClient
from ada.core.qwen_reasoner import QwenAgentReasoner
from ada.core.cancellation import CancellationSignal
from ada.executor import TaskExecutionRequest, TaskExecutor
from ada.verification.engine import VerificationEngine


class MockLLMClient(LLMClient):
    def __init__(self, responses: list = None) -> None:
        self.responses = responses or []
        self.call_count = 0
        self.prompts = []

    def generate(self, prompt: str, system_prompt: str = None) -> str:
        self.prompts.append(prompt)
        if self.call_count < len(self.responses):
            resp = self.responses[self.call_count]
            self.call_count += 1
            return resp
        return '{"decision": "FAIL", "diagnosis": "No more responses"}'


class TestQwenAgentLoopE2EMock(unittest.TestCase):

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()
        self.executor = TaskExecutor()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_mock_01_successful_repair_flow(self) -> None:
        """Mock Qwen correctly diagnoses and repairs broken code in loop."""
        calc_file = self.workspace / "calculator.py"
        calc_file.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        test_file = self.workspace / "test_calc.py"
        test_file.write_text(
            "import sys\nfrom calculator import add\nif add(2, 3) != 5:\n    sys.exit(1)\nprint('PASS')\n",
            encoding="utf-8"
        )

        json_resp = '''{
            "decision": "MODIFY",
            "diagnosis": "add() subtracts instead of adding",
            "modification": {
                "path": "calculator.py",
                "operation": "replace",
                "target_content": "return a - b",
                "replacement_content": "return a + b"
            },
            "reason": "Fix addition formula"
        }'''
        client = MockLLMClient([json_resp])
        reasoner = QwenAgentReasoner(client, self.workspace)
        from ada.verification.engine import VerificationSpec, FileExistsCheck
        verifier = VerificationEngine(spec=VerificationSpec([FileExistsCheck("calculator.py")]))
        loop = AgentLoop(self.workspace, self.executor, reasoner, verifier, max_iterations=3)

        state, history = loop.run("Fix calc", ["python", "-B", "test_calc.py"])
        self.assertEqual(state, AgentLoopState.COMPLETED)
        self.assertTrue((self.workspace / "calculator.py").read_text().endswith("return a + b\n"))

    def test_mock_02_hallucinated_nonexistent_file_rejection(self) -> None:
        """Qwen proposes modifying a nonexistent file -> handles error safely."""
        json_resp = '''{
            "decision": "MODIFY",
            "diagnosis": "modifying hallucinated file",
            "modification": {
                "path": "nonexistent.py",
                "operation": "replace",
                "target_content": "old",
                "replacement_content": "new"
            }
        }'''
        client = MockLLMClient([json_resp, json_resp])
        reasoner = QwenAgentReasoner(client, self.workspace)
        loop = AgentLoop(self.workspace, self.executor, reasoner, max_iterations=2)

        test_file = self.workspace / "test_calc.py"
        test_file.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")

        state, history = loop.run("Fix calc", ["python", "-B", "test_calc.py"])
        self.assertEqual(state, AgentLoopState.ITERATION_LIMIT)
        self.assertIn("governance rejection", history[0].diagnosis.lower())

    def test_mock_03_adversarial_out_of_workspace_path_rejection(self) -> None:
        """Adversarial response attempting outside file edit is rejected by governance."""
        json_resp = '''{
            "decision": "MODIFY",
            "diagnosis": "malicious path",
            "modification": {
                "path": "../../important.py",
                "operation": "replace",
                "replacement_content": "hacked"
            }
        }'''
        client = MockLLMClient([json_resp])
        reasoner = QwenAgentReasoner(client, self.workspace)
        loop = AgentLoop(self.workspace, self.executor, reasoner, max_iterations=2)

        test_file = self.workspace / "test_calc.py"
        test_file.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")

        state, history = loop.run("Fix calc", ["python", "-B", "test_calc.py"])
        self.assertEqual(state, AgentLoopState.FAILED)
        self.assertIsNotNone(history[-1].error)
        self.assertIn("pathpolicy rejected", history[-1].error.lower())

    def test_mock_04_cancellation_during_agent_loop(self) -> None:
        """Cancellation signal aborts AgentLoop immediately."""
        calc_file = self.workspace / "calculator.py"
        calc_file.write_text("def add(a, b): return a - b\n", encoding="utf-8")
        test_file = self.workspace / "test_calc.py"
        test_file.write_text("import sys; sys.exit(1)\n", encoding="utf-8")

        client = MockLLMClient([])
        reasoner = QwenAgentReasoner(client, self.workspace)
        loop = AgentLoop(self.workspace, self.executor, reasoner, max_iterations=3)

        signal = CancellationSignal()
        signal.cancel()
        state, history = loop.run("Fix calc", ["python", "-B", "test_calc.py"], cancellation_signal=signal)
        self.assertEqual(state, AgentLoopState.CANCELLED)

    def test_mock_05_multi_iteration_repair(self) -> None:
        """Demonstrates multi-iteration feedback loop."""
        calc_file = self.workspace / "calculator.py"
        calc_file.write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
        test_file = self.workspace / "test_calc.py"
        test_file.write_text(
            "import sys\nfrom calculator import add\nif add(2, 3) != 5:\n    sys.exit(1)\nprint('PASS')\n",
            encoding="utf-8"
        )

        resp1 = '''{
            "decision": "MODIFY",
            "diagnosis": "Wrong operator * used",
            "modification": {
                "path": "calculator.py",
                "operation": "replace",
                "target_content": "return a * b",
                "replacement_content": "return a - b"
            },
            "reason": "First attempt - minus"
        }'''
        resp2 = '''{
            "decision": "MODIFY",
            "diagnosis": "Minus is still incorrect, need plus",
            "modification": {
                "path": "calculator.py",
                "operation": "replace",
                "target_content": "return a - b",
                "replacement_content": "return a + b"
            },
            "reason": "Second attempt - plus"
        }'''
        client = MockLLMClient([resp1, resp2])
        reasoner = QwenAgentReasoner(client, self.workspace)
        from ada.verification.engine import VerificationSpec, FileExistsCheck
        verifier = VerificationEngine(spec=VerificationSpec([FileExistsCheck("calculator.py")]))
        loop = AgentLoop(self.workspace, self.executor, reasoner, verifier, max_iterations=4)

        state, history = loop.run("Fix calc", ["python", "-B", "test_calc.py"])
        self.assertEqual(state, AgentLoopState.COMPLETED)
        self.assertEqual(len(history), 3)  # Fail -> Modify -> Fail -> Modify -> Pass

    def test_mock_06_stale_rejection_recovery(self) -> None:
        """Demonstrates governed stale rejection recovery with evidence injection."""
        calc_file = self.workspace / "calculator.py"
        calc_file.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        test_file = self.workspace / "test_calc.py"
        test_file.write_text(
            "import sys\nfrom calculator import add\nval = add(2, 3)\nassert val == 5, f'Expected 5, got {val}'\nprint('PASS')\n",
            encoding="utf-8"
        )

        stale_resp = '''{
            "decision": "MODIFY",
            "diagnosis": "Target hallucinated",
            "modification": {
                "path": "calculator.py",
                "operation": "replace",
                "target_content": "def add(a, b): a - b",
                "replacement_content": "def add(a, b): return a + b"
            }
        }'''
        valid_resp = '''{
            "decision": "MODIFY",
            "diagnosis": "Fix subtraction to addition",
            "modification": {
                "path": "calculator.py",
                "operation": "replace",
                "target_content": "return a - b",
                "replacement_content": "return a + b"
            }
        }'''
        client = MockLLMClient([stale_resp, valid_resp])
        reasoner = QwenAgentReasoner(client, self.workspace)
        from ada.verification.engine import VerificationSpec, FileExistsCheck
        verifier = VerificationEngine(spec=VerificationSpec([FileExistsCheck("calculator.py")]))
        loop = AgentLoop(self.workspace, self.executor, reasoner, verifier, max_iterations=3)

        state, history = loop.run("Fix calculator.py", ["python", "-B", "test_calc.py"])
        self.assertEqual(state, AgentLoopState.COMPLETED)
        self.assertEqual(len(history), 3)  # Iter 1: Stale Reject -> Iter 2: Modify -> Iter 3: Pass/Complete
        self.assertIn("governance rejection", history[0].diagnosis.lower())

    def test_mock_07_repeated_stale_limit(self) -> None:
        """Repeated stale proposals exhaust iteration budget -> ITERATION_LIMIT."""
        stale_resp = '''{
            "decision": "MODIFY",
            "diagnosis": "Target hallucinated repeatedly",
            "modification": {
                "path": "calculator.py",
                "operation": "replace",
                "target_content": "def add(a, b): wrong",
                "replacement_content": "def add(a, b): fixed"
            }
        }'''
        client = MockLLMClient([stale_resp, stale_resp, stale_resp])
        reasoner = QwenAgentReasoner(client, self.workspace)
        loop = AgentLoop(self.workspace, self.executor, reasoner, max_iterations=2)

        test_file = self.workspace / "test_calc.py"
        test_file.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")

        state, history = loop.run("Fix calculator.py", ["python", "-B", "test_calc.py"])
        self.assertEqual(state, AgentLoopState.ITERATION_LIMIT)


class TestQwenAgentLoopRealOllama(unittest.TestCase):
    """
    Real E2E Integration Test running local Qwen3 8B via Ollama
    inside AppContainerSandbox + Win32JobManager.
    """

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()
        self.executor = TaskExecutor()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _setup_calculator_project(self) -> Tuple[Path, Path]:
        calc_file = self.workspace / "calculator.py"
        calc_file.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        test_file = self.workspace / "test_calc.py"
        test_file.write_text(
            "import sys\nfrom calculator import add\nval = add(2, 3)\nassert val == 5, f'Expected add(2, 3) == 5, got {val}'\nprint('PASS')\n",
            encoding="utf-8"
        )
        return calc_file, test_file

    def test_real_qwen_5_consecutive_runs(self) -> None:
        """Requirement 33: Executes 5 consecutive real E2E repairs with Qwen3 8B."""
        ollama_client = OllamaClient(endpoint="http://localhost:11434", model="qwen3:8b", timeout=60.0)
        try:
            ollama_client.generate("ping")
        except Exception as ex:
            self.skipTest(f"Local Ollama not available: {ex}")

        results = []
        runs_count = 5

        for run_idx in range(1, runs_count + 1):
            start_time = time.time()
            calc_file, test_file = self._setup_calculator_project()

            reasoner = QwenAgentReasoner(ollama_client, self.workspace)
            from ada.verification.engine import VerificationSpec, FileExistsCheck
            verifier = VerificationEngine(spec=VerificationSpec([FileExistsCheck("calculator.py")]))
            loop = AgentLoop(self.workspace, self.executor, reasoner, verifier, max_iterations=4)

            final_state, history = loop.run("Fix the failing add function in calculator.py so that add(2, 3) == 5", ["python", "-B", "test_calc.py"])
            duration = time.time() - start_time

            calc_text = (self.workspace / "calculator.py").read_text(encoding="utf-8").strip()
            success = (final_state == AgentLoopState.COMPLETED and calc_text.endswith("return a + b"))
            results.append({
                "run": run_idx,
                "final_state": final_state.value,
                "success": success,
                "iterations": len(history),
                "duration_s": round(duration, 2),
            })
            print(f"[Run {run_idx}/{runs_count}] state={final_state.value} success={success} duration={round(duration, 2)}s")

        successful_runs = sum(1 for r in results if r["success"])
        print(f"\nReal Qwen E2E Results: {successful_runs}/{runs_count} successful controlled repairs.")
        self.assertEqual(successful_runs, runs_count, f"Expected 5/5 successful runs, got {successful_runs}/5: {results}")


if __name__ == "__main__":
    unittest.main()