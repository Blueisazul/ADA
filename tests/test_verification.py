from ada.executor import TaskExecutor
from ada.core.cancellation import CancellationSignal
from ada.service.runtime import ProjectOrchestrator, ServiceStatus
from ada.core.models import Plan
"""
ADA vNext — Verification Engine Unit Tests
"""

import unittest
import tempfile
import sys
import os
from pathlib import Path

from ada.core.models import Project, TaskStatus
from ada.checkpoint.git_backend import compute_sha256
from ada.verification.engine import (
    VerificationEngine, VerificationSpec, FileExistsCheck, FileContainsCheck, CommandCheck,
    FileModifiedCheck, PythonSyntaxCheck, VerificationStatus
)

class TestVNextVerification(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = Project("Verif Proj", workspace=self.temp_dir)
        self.engine = VerificationEngine()
        self.task = self.project.add_task("Verif Task")

        # Create sample file
        self.sample_file = os.path.join(self.temp_dir, "output.py")
        with open(self.sample_file, "w", encoding="utf-8") as f:
            f.write("# OK: Generated Code\ndef main(): pass\n")

    def test_verification_checks_pass(self):
        spec = VerificationSpec([
            FileExistsCheck("output.py"),
            FileContainsCheck("output.py", "Generated Code"),
            CommandCheck(["python", "-m", "pip", "--version"]),
        ])
        res = self.engine.verify(self.project, self.task, spec=spec)
        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASSED)

    def test_verification_check_fails(self):
        spec = VerificationSpec([
            FileExistsCheck("missing.py"),
        ])
        res = self.engine.verify(self.project, self.task, spec=spec)
        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAILED)

if __name__ == "__main__":
    unittest.main()


class TestOrchestratorVerificationSeparation(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = Project("Orch Verif Proj", workspace=self.temp_dir)
        self.executor = TaskExecutor()
        self.verifier = VerificationEngine()
        self.orchestrator = ProjectOrchestrator(self.executor, self.verifier)

        # Create valid dummy script
        self.script_path = os.path.join(self.temp_dir, "run.py")
        with open(self.script_path, "w", encoding="utf-8") as f:
            f.write("print('OK')\n")

    def test_1_execution_success_verification_pass(self):
        task = self.project.add_task("Task 1")
        target_file = os.path.join(self.temp_dir, "target.txt")
        with open(target_file, "w", encoding="utf-8") as f:
            f.write("content")

        plan = Plan("plan-1", self.project.project_id, "obj 1", task_ids=[task.task_id])
        v_spec = VerificationSpec([FileExistsCheck("target.txt")])

        res = self.orchestrator.run(
            self.project,
            plan,
            task_commands={task.task_id: ["python", self.script_path]},
            verification_specs={task.task_id: v_spec},
        )
        self.assertEqual(res["status"], ServiceStatus.COMPLETED)
        self.assertIn(task.task_id, res["completed_task_ids"])
        self.assertEqual(len(res["failed_task_ids"]), 0)
        self.assertEqual(task.status, TaskStatus.COMPLETED)

    def test_2_execution_success_verification_fail(self):
        task = self.project.add_task("Task 2")
        plan = Plan("plan-2", self.project.project_id, "obj 2", task_ids=[task.task_id])
        v_spec = VerificationSpec([FileExistsCheck("missing_file.txt")])

        res = self.orchestrator.run(
            self.project,
            plan,
            task_commands={task.task_id: ["python", self.script_path]},
            verification_specs={task.task_id: v_spec},
        )
        self.assertEqual(res["status"], ServiceStatus.FAILED)
        self.assertNotIn(task.task_id, res["completed_task_ids"])
        self.assertIn(task.task_id, res["failed_task_ids"])
        self.assertEqual(task.status, TaskStatus.FAILED)
        self.assertIn(task.task_id, res["verification_results"])
        self.assertFalse(res["verification_results"][task.task_id].passed)

    def test_3_execution_failure_verification_not_run(self):
        task = self.project.add_task("Task 3")
        plan = Plan("plan-3", self.project.project_id, "obj 3", task_ids=[task.task_id])
        v_spec = VerificationSpec([FileExistsCheck("missing_file.txt")])

        res = self.orchestrator.run(
            self.project,
            plan,
            task_commands={task.task_id: ["python", os.path.join(self.temp_dir, "nonexistent.py")]},
            verification_specs={task.task_id: v_spec},
        )
        self.assertEqual(res["status"], ServiceStatus.FAILED)
        self.assertNotIn(task.task_id, res["completed_task_ids"])
        self.assertIn(task.task_id, res["failed_task_ids"])
        self.assertEqual(task.status, TaskStatus.FAILED)
        self.assertNotIn(task.task_id, res["verification_results"])

    def test_4_cancellation_before_completion(self):
        task = self.project.add_task("Task 4")
        plan = Plan("plan-4", self.project.project_id, "obj 4", task_ids=[task.task_id])
        v_spec = VerificationSpec([FileExistsCheck("run.py")])
        sig = CancellationSignal()
        sig.cancel()

        res = self.orchestrator.run(
            self.project,
            plan,
            task_commands={task.task_id: ["python", self.script_path]},
            verification_specs={task.task_id: v_spec},
            cancellation_signal=sig,
        )
        self.assertEqual(res["status"], ServiceStatus.CANCELLED)

    def test_5_dag_verification_failure_blocks_dependents(self):
        task_a = self.project.add_task("Task A")
        task_b = self.project.add_task("Task B")
        task_b.add_dependency(task_a.task_id)

        plan = Plan("plan-dag", self.project.project_id, "obj dag", task_ids=[task_a.task_id, task_b.task_id])
        v_spec_a = VerificationSpec([FileExistsCheck("missing_file.txt")])

        res = self.orchestrator.run(
            self.project,
            plan,
            task_commands={
                task_a.task_id: ["python", self.script_path],
                task_b.task_id: ["python", self.script_path],
            },
            verification_specs={task_a.task_id: v_spec_a},
        )
        self.assertEqual(res["status"], ServiceStatus.FAILED)
        self.assertEqual(task_a.status, TaskStatus.FAILED)
        self.assertIn(task_b.status, (TaskStatus.BLOCKED, TaskStatus.PENDING))
        self.assertNotIn(task_b.task_id, res["completed_task_ids"])
        self.assertNotIn(task_a.task_id, res["completed_task_ids"])

    def test_6_repeat_verification_failure_ten_times(self):
        for iteration in range(10):
            proj = Project(f"Repeat Proj {iteration}", workspace=self.temp_dir)
            t = proj.add_task("Task Repeat")
            plan = Plan(f"plan-rep-{iteration}", proj.project_id, "obj rep", task_ids=[t.task_id])
            v_spec = VerificationSpec([FileExistsCheck("missing_file_repeat.txt")])

            res = self.orchestrator.run(
                proj,
                plan,
                task_commands={t.task_id: ["python", self.script_path]},
                verification_specs={t.task_id: v_spec},
            )
            self.assertEqual(res["status"], ServiceStatus.FAILED, f"Iteration {iteration} status failed")
            self.assertNotIn(t.task_id, res["completed_task_ids"], f"Iteration {iteration} task completed improperly")
            self.assertIn(t.task_id, res["failed_task_ids"], f"Iteration {iteration} task missing from failed")
            self.assertEqual(t.status, TaskStatus.FAILED, f"Iteration {iteration} status mismatch")


class TestDeterministicMutationAndSyntaxChecks(unittest.TestCase):
    """
    Phase 8.5-E2.1: Deterministic unit tests for FileModifiedCheck and PythonSyntaxCheck.
    Validates mutation evidence and static syntax correctness without side-effects or code execution.
    """

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = Project("Verif Proj", workspace=self.temp_dir)
        self.engine = VerificationEngine()
        self.task = self.project.add_task("Test Task")

    # --- FileModifiedCheck Tests ---

    def test_file_modified_preexisting_without_changes_fails(self):
        """1. Archivo preexistente sin cambios -> FAIL (pre_hash == current_hash)."""
        calc_path = os.path.join(self.temp_dir, "calculator.py")
        with open(calc_path, "w", encoding="utf-8") as f:
            f.write("def add(a, b): return a + b\n")

        pre_hash = compute_sha256(Path(calc_path))
        self.assertIsNotNone(pre_hash)

        # Execution performed NO mutation on calculator.py
        check = FileModifiedCheck("calculator.py", pre_hash=pre_hash)
        spec = VerificationSpec([check])
        res = self.engine.verify(self.project, self.task, spec=spec)

        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAILED)
        self.assertIn("was not modified (hash unchanged", res.checks[0].details)

    def test_file_modified_preexisting_with_changes_passes(self):
        """2. Archivo preexistente modificado -> PASS (pre_hash != current_hash)."""
        calc_path = os.path.join(self.temp_dir, "calculator.py")
        with open(calc_path, "w", encoding="utf-8") as f:
            f.write("def add(a, b): return a + b\n")

        pre_hash = compute_sha256(Path(calc_path))

        # Mutation: subtract is added
        with open(calc_path, "a", encoding="utf-8") as f:
            f.write("def subtract(a, b): return a - b\n")

        check = FileModifiedCheck("calculator.py", pre_hash=pre_hash)
        spec = VerificationSpec([check])
        res = self.engine.verify(self.project, self.task, spec=spec)

        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASSED)
        self.assertIn("was modified (hash changed", res.checks[0].details)

    def test_file_modified_nonexistent_before_and_created_passes(self):
        """3. Archivo inexistente antes y creado -> PASS."""
        new_path = os.path.join(self.temp_dir, "new_module.py")
        self.assertFalse(os.path.exists(new_path))

        # File is created during execution
        with open(new_path, "w", encoding="utf-8") as f:
            f.write("# newly created file\n")

        check = FileModifiedCheck("new_module.py", pre_hash=None, existed_before=False)
        spec = VerificationSpec([check])
        res = self.engine.verify(self.project, self.task, spec=spec)

        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASSED)
        self.assertIn("was created", res.checks[0].details)

    def test_file_modified_nonexistent_and_still_missing_fails(self):
        """4. Archivo inexistente y sigue inexistente -> FAIL."""
        check = FileModifiedCheck("missing_target.py")
        spec = VerificationSpec([check])
        res = self.engine.verify(self.project, self.task, spec=spec)

        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAILED)
        self.assertIn("does not exist", res.checks[0].details)

    def test_file_modified_path_is_directory_fails(self):
        """5. Path que apunta a directorio -> FAIL."""
        dir_path = os.path.join(self.temp_dir, "some_dir")
        os.makedirs(dir_path, exist_ok=True)

        check = FileModifiedCheck("some_dir")
        spec = VerificationSpec([check])
        res = self.engine.verify(self.project, self.task, spec=spec)

        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAILED)
        self.assertIn("is a directory, not a regular file", res.checks[0].details)

    def test_file_modified_invalid_pre_hash_fails(self):
        """6. Hash previo incorrecto / malformado -> FAIL."""
        calc_path = os.path.join(self.temp_dir, "calculator.py")
        with open(calc_path, "w", encoding="utf-8") as f:
            f.write("def add(a, b): return a + b\n")

        # Invalid format (not 64-char hex)
        check_bad_hex = FileModifiedCheck("calculator.py", pre_hash="invalid_hash_string")
        res1 = self.engine.verify(self.project, self.task, spec=VerificationSpec([check_bad_hex]))
        self.assertFalse(res1.passed)
        self.assertIn("Invalid pre_hash format", res1.checks[0].details)

        # Inconsistent existed_before=True with pre_hash=None
        check_missing_pre = FileModifiedCheck("calculator.py", pre_hash=None, existed_before=True)
        res2 = self.engine.verify(self.project, self.task, spec=VerificationSpec([check_missing_pre]))
        self.assertFalse(res2.passed)
        self.assertIn("pre_hash is required when existed_before is True", res2.checks[0].details)

    def test_file_modified_content_changes_produce_different_hashes(self):
        """7. Cambios de contenido producen hashes distintos -> PASS."""
        target_path = os.path.join(self.temp_dir, "data.txt")
        with open(target_path, "w", encoding="utf-8") as f:
            f.write("initial state\n")

        h1 = compute_sha256(Path(target_path))

        with open(target_path, "w", encoding="utf-8") as f:
            f.write("modified state\n")

        h2 = compute_sha256(Path(target_path))
        self.assertNotEqual(h1, h2)

        check = FileModifiedCheck("data.txt", pre_hash=h1)
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASSED)

    # --- PythonSyntaxCheck Tests ---

    def test_python_syntax_valid_file_passes(self):
        """8. Python válido -> PASS."""
        py_path = os.path.join(self.temp_dir, "valid.py")
        with open(py_path, "w", encoding="utf-8") as f:
            f.write("def add(a: int, b: int) -> int:\n    return a + b\n")

        check = PythonSyntaxCheck("valid.py")
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASSED)
        self.assertIn("is syntactically valid Python", res.checks[0].details)

    def test_python_syntax_invalid_syntax_fails(self):
        """9. Python con SyntaxError -> FAIL."""
        py_path = os.path.join(self.temp_dir, "invalid.py")
        with open(py_path, "w", encoding="utf-8") as f:
            f.write("def broken_syntax(a, b):\n    return a +\n")

        check = PythonSyntaxCheck("invalid.py")
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAILED)
        self.assertIn("SyntaxError", res.checks[0].details)
        self.assertEqual(res.checks[0].metadata.get("error"), "SyntaxError")

    def test_python_syntax_error_reports_lineno_and_message(self):
        """10. Error de sintaxis reporta línea y mensaje útil."""
        py_path = os.path.join(self.temp_dir, "broken_line3.py")
        with open(py_path, "w", encoding="utf-8") as f:
            f.write("x = 1\ny = 2\ndef foo(:\n    pass\n")

        check = PythonSyntaxCheck("broken_line3.py")
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertFalse(res.passed)
        meta = res.checks[0].metadata
        self.assertEqual(meta.get("error"), "SyntaxError")
        self.assertEqual(meta.get("lineno"), 3)
        self.assertTrue(bool(meta.get("msg")))
        self.assertIn("line 3", res.checks[0].details)

    def test_python_syntax_missing_file_fails_cleanly(self):
        """11. Archivo inexistente -> FAIL limpio."""
        check = PythonSyntaxCheck("nonexistent.py")
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAILED)
        self.assertIn("does not exist", res.checks[0].details)
        self.assertEqual(res.checks[0].metadata.get("error"), "file_not_found")

    def test_python_syntax_directory_path_fails_cleanly(self):
        """12. Path a directorio -> FAIL limpio."""
        dir_path = os.path.join(self.temp_dir, "mypackage")
        os.makedirs(dir_path, exist_ok=True)

        check = PythonSyntaxCheck("mypackage")
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAILED)
        self.assertIn("is a directory, not a regular file", res.checks[0].details)
        self.assertEqual(res.checks[0].metadata.get("error"), "is_directory")

    def test_python_syntax_utf8_valid_passes(self):
        """13. Archivo UTF-8 válido -> PASS."""
        py_path = os.path.join(self.temp_dir, "utf8_module.py")
        with open(py_path, "w", encoding="utf-8") as f:
            f.write(
                "# Módulo con caracteres especiales: acentos (á, é, í, ó, ú), ñ y símbolos €\n"
                "def calcular_precio(monto: float) -> str:\n"
                "    \"\"\"Calcula el total con símbolo de moneda.\"\"\"\n"
                "    return f'{monto:.2f} €'\n"
            )

        check = PythonSyntaxCheck("utf8_module.py")
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASSED)
        self.assertIn("is syntactically valid Python", res.checks[0].details)


from unittest.mock import patch, MagicMock
from ada.tools.execution.job import JobExecutionResult
from ada.tools.execution.types import ExecutionStatus, ExecutionMode
from ada.tools.execution.sandbox import NetworkMode

class TestCommandCheckExecutionSubstrate(unittest.TestCase):
    """
    E.2-B.1: Unit tests for CommandCheck migrated to canonical ExecutionSubstrate (SandboxManager).
    Validates result semantics (success, exit_code != 0, timeout, cancellation, setup/spawn error, workspace, output limit).
    """

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = Project("CommandCheck Substrate Proj", workspace=self.temp_dir)
        self.engine = VerificationEngine()
        self.task = self.project.add_task("CommandCheck Task")

    def test_1_successful_command(self):
        """1. Successful command: exit_code=0, timed_out=False, cancelled=False -> passed=True."""
        check = CommandCheck(["python", "-c", "import sys; sys.exit(0)"])
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASSED)
        self.assertIn("exit code 0", res.checks[0].details)

    def test_2_failed_command(self):
        """2. Failed command: exit_code != 0, status=COMPLETED -> passed=False."""
        check = CommandCheck(["python", "-c", "import sys; sys.stderr.write('err_msg'); sys.exit(2)"])
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAILED)
        self.assertIn("exit_code=2", res.checks[0].details)
        self.assertIn("err_msg", res.checks[0].details)

    def test_3_timeout_command(self):
        """3. Timeout: timed_out=True -> passed=False (does not rely on exit_code == 1)."""
        mock_result = JobExecutionResult(
            exit_code=1,
            stdout="",
            stderr="Timeout occurred",
            timed_out=True,
            output_truncated=False,
            duration_ms=30000,
            cancelled=False,
        )
        with patch("ada.verification.engine.SandboxManager") as mock_mgr_cls:
            mock_mgr = MagicMock()
            mock_mgr.execute.return_value = mock_result
            mock_mgr_cls.return_value = mock_mgr

            check = CommandCheck(["python", "-c", "import time; time.sleep(60)"])
            res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
            self.assertFalse(res.passed)
            self.assertEqual(res.status, VerificationStatus.FAILED)
            self.assertIn("timed_out=True", res.checks[0].details)

    def test_4_cancellation_command(self):
        """4. Cancellation: cancelled=True -> passed=False (does not rely on exit_code == 1)."""
        mock_result = JobExecutionResult(
            exit_code=1,
            stdout="",
            stderr="Cancelled by signal",
            timed_out=False,
            output_truncated=False,
            duration_ms=500,
            cancelled=True,
        )
        with patch("ada.verification.engine.SandboxManager") as mock_mgr_cls:
            mock_mgr = MagicMock()
            mock_mgr.execute.return_value = mock_result
            mock_mgr_cls.return_value = mock_mgr

            check = CommandCheck(["python", "-c", "import time; time.sleep(60)"])
            res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
            self.assertFalse(res.passed)
            self.assertEqual(res.status, VerificationStatus.FAILED)
            self.assertIn("cancelled=True", res.checks[0].details)

    def test_5_setup_spawn_exception(self):
        """5. Setup/spawn exception: Substrate exception -> passed=False without inventing exit_code."""
        with patch("ada.verification.engine.SandboxManager") as mock_mgr_cls:
            mock_mgr = MagicMock()
            mock_mgr.execute.side_effect = RuntimeError("Spawn failed: Binary corrupted")
            mock_mgr_cls.return_value = mock_mgr

            check = CommandCheck(["corrupted_binary"])
            res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
            self.assertFalse(res.passed)
            self.assertEqual(res.status, VerificationStatus.FAILED)
            self.assertIn("Command check execution error: Spawn failed: Binary corrupted", res.checks[0].details)

    def test_6_workspace_and_spec_parameters(self):
        """6. Workspace and ExecutionSpec parameters: cwd resolved, HOST_CONTAINED, DENY, max_output_chars=20000."""
        with patch("ada.verification.engine.SandboxManager") as mock_mgr_cls:
            mock_mgr = MagicMock()
            mock_mgr.execute.return_value = JobExecutionResult(
                exit_code=0, stdout="ok", stderr="", timed_out=False, output_truncated=False, duration_ms=10, cancelled=False
            )
            mock_mgr_cls.return_value = mock_mgr

            check = CommandCheck(["python", "--version"])
            res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))

            self.assertTrue(res.passed)
            mock_mgr.execute.assert_called_once()
            exec_spec = mock_mgr.execute.call_args[0][0]
            self.assertEqual(exec_spec.cwd, Path(self.temp_dir).resolve())
            self.assertEqual(exec_spec.execution_mode, ExecutionMode.HOST_CONTAINED)
            self.assertEqual(exec_spec.network_mode, NetworkMode.DENY)
            self.assertEqual(exec_spec.max_output_chars, 20_000)

    def test_7_output_details_available(self):
        """7. Output: stdout/stderr available to build result details within 20,000 char contract."""
        check = CommandCheck(["python", "-c", "import sys; sys.stdout.write('stdout log output'); sys.exit(1)"])
        res = self.engine.verify(self.project, self.task, spec=VerificationSpec([check]))
        self.assertFalse(res.passed)
        self.assertIn("stdout log output", res.checks[0].details)
