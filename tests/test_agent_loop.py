#type: ignore
""",
Mandatory UNIT Test Suite for ADA 0.3 AgentLoop Engine (Phase 19).
"""

import os, sys, tempfile, unittest
# from pathlib import Path
from pathlib import Path
from typing import List, Tuple

from ada.core.agent_loop import (
    AgentLoop,
    AgentLoopState,
    AgentDecision,
    AgentDecisionType,
    FileModificationRequest,
    DeterministicReasoner,
    AgentIteration,
)
from ada.executor import (
    TaskExecutor,
    TaskExecutionRequest,
    TaskExecutionResult,
)
from ada.core.cancellation import CancellationSignal
from ada.core.models import TaskStatus
from ada.security.policy import PathTraversalError, WorkspaceViolationError
from ada.verification.engine import VerificationEngine, VerificationResult


class MockTaskExecutor(TaskExecutor):
    """Mock TaskExecutor for deterministic unit testing of AgentLoop flow."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.execution_calls: List[TaskExecutionRequest] = []
        self.results_queue: List[TaskExecutionResult] = []

    def queue_result(self, exit_code: int, stdout: str = "", stderr: str = "", cancelled: bool = False) -> None:
        res = TaskExecutionResult(
            task_id="mock_task",
            success=(exit_code == 0),
            status=TaskStatus.CANCELLED if cancelled else (TaskStatus.COMPLETED if exit_code == 0 else TaskStatus.FAILED),
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=10,
            timed_out=False,
            cancelled=cancelled,
            error=None,
            metadata={},
        )
        self.results_queue.append(res)

    def execute(
        self,
        project=None,
        task=None,
        request: TaskExecutionRequest = None,
        cancellation_signal: CancellationSignal = None,
    ) -> TaskExecutionResult:
        self.execution_calls.append(request)
        if cancellation_signal and cancellation_signal.is_cancelled():
            return TaskExecutionResult(
                task_id="mock_task",
                success=False,
                status=TaskStatus.CANCELLED,
                exit_code=137,
                stdout="",
                stderr="Process cancelled",
                duration_ms=5,
                timed_out=False,
                cancelled=True,
                error="Cancelled",
                metadata={},
            )

        if self.results_queue:
            return self.results_queue.pop(0)

        calc_path = self.workspace / "calculator.py"
        if calc_path.exists() and "return a + b" in calc_path.read_text(encoding="utf-8"):
            return TaskExecutionResult(
                task_id="mock_task",
                success=True,
                status=TaskStatus.COMPLETED,
                exit_code=0,
                stdout="test_add PASS",
                stderr="",
                duration_ms=10,
                timed_out=False,
                cancelled=False,
                error=None,
                metadata={},
            )

        return TaskExecutionResult(
            task_id="mock_task",
            success=False,
            status=TaskStatus.FAILED,
            exit_code=1,
            stdout="AssertionError: -2 != 4",
            stderr="FAILED (failures=1)",
            duration_ms=10,
            timed_out=False,
            cancelled=False,
            error="Test failed",
            metadata={},
        )


class TestAgentLoopEngine(unittest.TestCase):
    """Unit test suite validating all 8 mandatory AgentLoop invariants."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.ws = Path(self.temp_dir.name).resolve()
        self.mock_executor = MockTaskExecutor(self.ws)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_1_successful_repair(self) -> None:
        """Test 1: Broken code -> diagnose -> modify -> test -> PASS -> COMPLETED."""
        calc_file = self.ws / "calculator.py"
        calc_file.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

        mod_req = FileModificationRequest(
            path=Path("calculator.py"),
            target_content="return a - b",
            replacement_content="return a + b",
            reason="Fix addition operator",
        )
        reasoner = DeterministicReasoner(repair_rules={"AssertionError": mod_req})

        loop = AgentLoop(
            workspace=self.ws,
            task_executor=self.mock_executor,
            reasoner=reasoner,
            max_iterations=5,
        )

        state, history = loop.run(
            objective="Fix addition function in calculator.py",
            initial_command=["python", "-m", "unittest", "test_calculator.py"],
        )

        self.assertEqual(state, AgentLoopState.COMPLETED)
        self.assertGreaterEqual(len(history), 2)
        self.assertTrue(calc_file.exists())
        self.assertIn("return a + b", calc_file.read_text(encoding="utf-8"))

    def test_2_verification_failure(self) -> None:
        """Test 2: Execution succeeds but domain verification fails -> FAILED."""
        self.mock_executor.queue_result(exit_code=0, stdout="Tests executed")

        class RejectVerificationEngine(VerificationEngine):
            def verify(self, project_id: str, execution_result=None, **kwargs):
                from ada.verification.engine import VerificationStatus
                return VerificationResult(task_id='mock', passed=False, status=VerificationStatus.FAILED, summary='fail', details='fail', checks=[])

        reasoner = DeterministicReasoner()
        loop = AgentLoop(
            workspace=self.ws,
            task_executor=self.mock_executor,
            reasoner=reasoner,
            verification_engine=RejectVerificationEngine(),
            max_iterations=1,
        )

        state, history = loop.run(
            objective="Execute task with strict verification",
            initial_command=["python", "script.py"],
        )

        self.assertNotEqual(state, AgentLoopState.COMPLETED)

    def test_3_iteration_limit(self) -> None:
        """Test 3: 5 consecutive failures result in ITERATION_LIMIT."""
        for _ in range(10):
            self.mock_executor.queue_result(exit_code=1, stderr="Persistent Failure")

        reasoner = DeterministicReasoner()
        loop = AgentLoop(
            workspace=self.ws,
            task_executor=self.mock_executor,
            reasoner=reasoner,
            max_iterations=5,
        )

        state, history = loop.run(
            objective="Impossible task",
            initial_command=["python", "script.py"],
        )

        self.assertEqual(state, AgentLoopState.ITERATION_LIMIT)
        self.assertEqual(len(history), 6)

    def test_4_cancellation(self) -> None:
        """Test 4: CancellationSignal triggers CANCELLED and halts loop."""
        sig = CancellationSignal()
        sig.cancel()

        reasoner = DeterministicReasoner()
        loop = AgentLoop(
            workspace=self.ws,
            task_executor=self.mock_executor,
            reasoner=reasoner,
            max_iterations=5,
        )

        state, history = loop.run(
            objective="Task to cancel",
            initial_command=["python", "script.py"],
            cancellation_signal=sig,
        )

        self.assertEqual(state, AgentLoopState.CANCELLED)

    def test_5_unauthorized_modification(self) -> None:
        """Test 5: PathPolicy blocks modification outside workspace."""
        self.mock_executor.queue_result(exit_code=1, stderr="Security Failure")

        mod_req = FileModificationRequest(
            path=Path("../escape.py"),
            replacement_content="malicious",
            reason="Escape attempt",
        )
        reasoner = DeterministicReasoner(repair_rules={"Security Failure": mod_req})

        loop = AgentLoop(
            workspace=self.ws,
            task_executor=self.mock_executor,
            reasoner=reasoner,
            max_iterations=2,
        )

        state, history = loop.run(
            objective="Test security policy",
            initial_command=["python", "script.py"],
        )

        self.assertEqual(state, AgentLoopState.FAILED)
        self.assertIn("denied", history[-1].error.lower())

    def test_6_execution_failure(self) -> None:
        """Test 6: Execution failure is observed and recorded in telemetry."""
        self.mock_executor.queue_result(exit_code=2, stderr="SyntaxError")

        reasoner = DeterministicReasoner()
        loop = AgentLoop(
            workspace=self.ws,
            task_executor=self.mock_executor,
            reasoner=reasoner,
            max_iterations=1,
        )

        state, history = loop.run(
            objective="Task with syntax error",
            initial_command=["python", "bad.py"],
        )

        self.assertEqual(history[0].exit_code, 2)
        self.assertEqual(history[0].execution_success, False)

    def test_7_no_direct_process_execution(self) -> None:
        """Test 7: Verify AgentLoop delegates all executions to TaskExecutor."""
        calc_file = self.ws / "calculator.py"
        calc_file.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

        mod_req = FileModificationRequest(
            path=Path("calculator.py"),
            target_content="return a - b",
            replacement_content="return a + b",
            reason="Fix addition operator",
        )
        reasoner = DeterministicReasoner(repair_rules={"AssertionError": mod_req})

        loop = AgentLoop(
            workspace=self.ws,
            task_executor=self.mock_executor,
            reasoner=reasoner,
            max_iterations=3,
        )

        loop.run(
            objective="Delegation test",
            initial_command=["python", "test.py"],
        )

        self.assertGreaterEqual(len(self.mock_executor.execution_calls), 1)

    def test_8_deterministic_repair(self) -> None:
        """Test 8: Identical inputs produce identical execution histories."""
        mod_req = FileModificationRequest(
            path=Path("calc.py"),
            replacement_content="x = 1",
            reason="Fix x",
        )
        reasoner1 = DeterministicReasoner(repair_rules={"Fail": mod_req})
        reasoner2 = DeterministicReasoner(repair_rules={"Fail": mod_req})

        exec1 = MockTaskExecutor(self.ws)
        exec1.queue_result(exit_code=1, stderr="Fail")
        exec1.queue_result(exit_code=0, stdout="PASS")

        exec2 = MockTaskExecutor(self.ws)
        exec2.queue_result(exit_code=1, stderr="Fail")
        exec2.queue_result(exit_code=0, stdout="PASS")

        loop1 = AgentLoop(workspace=self.ws, task_executor=exec1, reasoner=reasoner1)
        loop2 = AgentLoop(workspace=self.ws, task_executor=exec2, reasoner=reasoner2)

        s1, h1 = loop1.run("Fix calc", ["python", "calc.py"])
        s2, h2 = loop2.run("Fix calc", ["python", "calc.py"])

        self.assertEqual(s1, s2)
        self.assertEqual(len(h1), len(h2))
        self.assertEqual(h1[0].exit_code, h2[0].exit_code)


if __name__ == "__main__":
    unittest.main()
