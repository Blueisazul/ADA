"""Tests for ADA Verification Engine (Phase 11.5)."""

import unittest
import tempfile
import shutil
import inspect
from pathlib import Path

from ada.project import Project
from ada.task import Task, TaskStatus
from ada.executor import TaskExecutor, TaskExecutionResult
from ada.verification import (
    VerificationEngine,
    VerificationResult,
    VerificationStatus,
    VerificationSpec,
    VerificationCheckResult,
    BaseVerificationCheck,
    ExecutionCheck,
    FileExistsCheck,
    DirectoryExistsCheck,
    FileContainsCheck,
    CommandCheck,
)


class TestVerificationEngine(unittest.TestCase):
    """Test suite for VerificationEngine, checks, specs, results, and security boundaries."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir) / "ws"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.project = Project.create(
            name="verification-test-project",
            workspace=self.workspace,
            description="Test project for verification engine",
        )
        self.executor = TaskExecutor()
        self.verifier = VerificationEngine(executor=self.executor)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- Models & Serialization ---

    def test_verification_status_parsing(self):
        self.assertEqual(VerificationStatus.from_str("passed"), VerificationStatus.PASSED)
        self.assertEqual(VerificationStatus.from_str("FAILED"), VerificationStatus.FAILED)
        self.assertEqual(VerificationStatus.from_str("skipped"), VerificationStatus.SKIPPED)

        with self.assertRaises(ValueError):
            VerificationStatus.from_str("INVALID_STATUS")

    def test_spec_and_result_serialization_roundtrip(self):
        spec = VerificationSpec(
            checks=[
                ExecutionCheck(),
                FileExistsCheck("backend/api.py"),
                FileContainsCheck("backend/api.py", "class User"),
            ]
        )

        spec_data = spec.to_dict()
        restored_spec = VerificationSpec.from_dict(spec_data)
        self.assertEqual(len(restored_spec.checks), 3)
        self.assertIsInstance(restored_spec.checks[0], ExecutionCheck)
        self.assertIsInstance(restored_spec.checks[1], FileExistsCheck)
        self.assertIsInstance(restored_spec.checks[2], FileContainsCheck)

        task = self.project.add_task(title="Serialization Test Task")
        res = VerificationResult(
            task_id=task.task_id,
            passed=True,
            status=VerificationStatus.PASSED,
            summary="3/3 checks passed",
            details="- [PASS] Execution Check: Exit code 0",
            checks=[
                VerificationCheckResult("c1", "Exec Check", True, True, "Exit code 0"),
            ],
        )

        res_data = res.to_dict()
        restored_res = VerificationResult.from_dict(res_data)
        self.assertEqual(restored_res.task_id, task.task_id)
        self.assertEqual(restored_res.passed, True)
        self.assertEqual(restored_res.status, VerificationStatus.PASSED)
        self.assertEqual(len(restored_res.checks), 1)

    # --- Execution Check ---

    def test_execution_check(self):
        task = self.project.add_task(title="Exec Check Task")

        exec_success = TaskExecutionResult(
            task_id=task.task_id,
            success=True,
            status=TaskStatus.COMPLETED,
            exit_code=0,
            stdout="OK",
            stderr="",
            duration_ms=10,
            timed_out=False,
            output_truncated=False,
        )

        chk = ExecutionCheck()
        chk_res = chk.run(self.project, task, execution_result=exec_success)
        self.assertTrue(chk_res.passed)

        exec_fail = TaskExecutionResult(
            task_id=task.task_id,
            success=False,
            status=TaskStatus.FAILED,
            exit_code=1,
            stdout="",
            stderr="Error",
            duration_ms=10,
            timed_out=False,
            output_truncated=False,
            error="Failed",
        )

        chk_res_fail = chk.run(self.project, task, execution_result=exec_fail)
        self.assertFalse(chk_res_fail.passed)

    # --- Filesystem Checks ---

    def test_file_exists_check(self):
        target_file = self.workspace / "backend" / "api.py"
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text("print('api')", encoding="utf-8")

        task = self.project.add_task(title="File Exists Task")

        chk_pass = FileExistsCheck("backend/api.py")
        res_pass = chk_pass.run(self.project, task)
        self.assertTrue(res_pass.passed)

        chk_fail = FileExistsCheck("backend/nonexistent.py")
        res_fail = chk_fail.run(self.project, task)
        self.assertFalse(res_fail.passed)

    def test_directory_exists_check(self):
        target_dir = self.workspace / "frontend" / "components"
        target_dir.mkdir(parents=True, exist_ok=True)

        task = self.project.add_task(title="Dir Exists Task")

        chk_pass = DirectoryExistsCheck("frontend/components")
        res_pass = chk_pass.run(self.project, task)
        self.assertTrue(res_pass.passed)

        chk_fail = DirectoryExistsCheck("frontend/missing_dir")
        res_fail = chk_fail.run(self.project, task)
        self.assertFalse(res_fail.passed)

    def test_file_contains_check(self):
        target_file = self.workspace / "models.py"
        target_file.write_text("class User:\n    pass\n", encoding="utf-8")

        task = self.project.add_task(title="File Contains Task")

        chk_pass = FileContainsCheck("models.py", "class User")
        res_pass = chk_pass.run(self.project, task)
        self.assertTrue(res_pass.passed)

        chk_fail = FileContainsCheck("models.py", "class Admin")
        res_fail = chk_fail.run(self.project, task)
        self.assertFalse(res_fail.passed)

    # --- Workspace Confinement & Path Security ---

    def test_workspace_confinement_rejects_path_traversal(self):
        task = self.project.add_task(title="Security Test Task")

        chk_traversal = FileExistsCheck("../secret.txt")
        res = chk_traversal.run(self.project, task)
        self.assertFalse(res.passed)
        self.assertIn("outside workspace", res.details)

    def test_workspace_confinement_rejects_outside_absolute(self):
        task = self.project.add_task(title="Security Absolute Task")
        outside_path = str(Path(self.tmp_dir) / "outside.txt")

        chk_absolute = FileExistsCheck(outside_path)
        res = chk_absolute.run(self.project, task)
        self.assertFalse(res.passed)
        self.assertIn("outside workspace", res.details)

    # --- Required vs Optional Checks Aggregation ---

    def test_required_and_optional_checks_aggregation(self):
        task = self.project.add_task(title="Aggregation Task")
        f_pass = self.workspace / "req.txt"
        f_pass.write_text("data", encoding="utf-8")

        spec = VerificationSpec(
            checks=[
                FileExistsCheck("req.txt", required=True),        # PASS
                FileExistsCheck("missing.txt", required=False),   # FAIL (Optional)
            ]
        )

        res = self.verifier.verify(self.project, task, spec=spec)
        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASSED)

        spec_fail = VerificationSpec(
            checks=[
                FileExistsCheck("missing.txt", required=True),   # FAIL (Required)
                FileExistsCheck("req.txt", required=False),       # PASS
            ]
        )

        res_fail = self.verifier.verify(self.project, task, spec=spec_fail)
        self.assertFalse(res_fail.passed)
        self.assertEqual(res_fail.status, VerificationStatus.FAILED)

    # --- Command Verification Check ---

    def test_command_check_execution(self):
        script = self.workspace / "verify_app.py"
        script.write_text("print('verification_ok')\n", encoding="utf-8")

        task = self.project.add_task(title="Command Verification Task")

        chk = CommandCheck(command=["python", "verify_app.py"])
        chk_res = chk.run(self.project, task, executor=self.executor)
        self.assertTrue(chk_res.passed)

    # --- Integration Scenarios ---

    def test_integration_scenario_1_successful_task_and_verification(self):
        # Scenario 1: Task executes exit code 0 AND produces expected artifact -> PASSED
        app = self.workspace / "build.py"
        app.write_text("import pathlib; pathlib.Path('dist/output.bin').parent.mkdir(exist_ok=True); pathlib.Path('dist/output.bin').write_text('build')\n", encoding="utf-8")

        task = self.project.add_task(title="Build Task")
        task.set_status(TaskStatus.READY)

        exec_res = self.executor.execute(self.project, task, ["python", "build.py"])
        self.assertTrue(exec_res.success)

        spec = VerificationSpec(
            checks=[
                ExecutionCheck(),
                FileExistsCheck("dist/output.bin"),
            ]
        )

        verif_res = self.verifier.verify(self.project, task, execution_result=exec_res, spec=spec)
        self.assertTrue(verif_res.passed)
        self.assertEqual(verif_res.status, VerificationStatus.PASSED)

    def test_integration_scenario_2_exec_success_but_verification_fails(self):
        # Scenario 2: Program exits with 0 BUT expected output artifact is missing -> FAILED!
        # Demonstrates that execution success != verification pass.
        app = self.workspace / "noop.py"
        app.write_text("print('did nothing')\n", encoding="utf-8")

        task = self.project.add_task(title="Noop Build Task")
        task.set_status(TaskStatus.READY)

        exec_res = self.executor.execute(self.project, task, ["python", "noop.py"])
        self.assertTrue(exec_res.success)
        self.assertEqual(exec_res.exit_code, 0)

        spec = VerificationSpec(
            checks=[
                ExecutionCheck(),
                FileExistsCheck("expected_artifact.txt"),
            ]
        )

        verif_res = self.verifier.verify(self.project, task, execution_result=exec_res, spec=spec)
        self.assertFalse(verif_res.passed)
        self.assertEqual(verif_res.status, VerificationStatus.FAILED)

    def test_integration_scenario_3_failed_execution(self):
        # Scenario 3: Task execution fails (exit_code != 0) -> Verification FAILED
        app = self.workspace / "crash.py"
        app.write_text("import sys; sys.exit(1)\n", encoding="utf-8")

        task = self.project.add_task(title="Crash Task")
        task.set_status(TaskStatus.READY)

        exec_res = self.executor.execute(self.project, task, ["python", "crash.py"])
        self.assertFalse(exec_res.success)

        spec = VerificationSpec(checks=[ExecutionCheck()])
        verif_res = self.verifier.verify(self.project, task, execution_result=exec_res, spec=spec)
        self.assertFalse(verif_res.passed)
        self.assertEqual(verif_res.status, VerificationStatus.FAILED)

    def test_integration_scenario_4_multiple_checks_partial_failure(self):
        # Scenario 4: Multiple checks where 2 pass and 1 required fails -> FAILED
        f1 = self.workspace / "f1.txt"
        f1.write_text("data1", encoding="utf-8")

        f2 = self.workspace / "f2.txt"
        f2.write_text("wrong_data", encoding="utf-8")

        task = self.project.add_task(title="Multi Check Task")

        spec = VerificationSpec(
            checks=[
                FileExistsCheck("f1.txt", required=True),                         # PASS
                FileExistsCheck("f2.txt", required=True),                         # PASS
                FileContainsCheck("f2.txt", "expected_keyword", required=True),   # FAIL
            ]
        )

        verif_res = self.verifier.verify(self.project, task, spec=spec)
        self.assertFalse(verif_res.passed)
        self.assertEqual(verif_res.status, VerificationStatus.FAILED)

    # --- Purity Structural Test (No Direct Subprocess) ---

    def test_no_direct_subprocess_in_verification(self):
        import ada.verification as verif_mod

        src = inspect.getsource(verif_mod)

        forbidden_patterns = [
            "subprocess.run",
            "subprocess.Popen",
            "os.system",
            "shell=True",
            "eval(",
            "exec(",
            "CreateProcess",
            "ctypes",
        ]

        for pattern in forbidden_patterns:
            self.assertNotIn(
                pattern,
                src,
                f"Forbidden execution pattern '{pattern}' found in ada/verification.py! VerificationEngine must not execute low-level process functions directly.",
            )


if __name__ == "__main__":
    unittest.main()
