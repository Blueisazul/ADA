"""Tests for ADA Task Executor (Phase 11.4)."""

import unittest
import tempfile
import shutil
import inspect
from pathlib import Path

from ada.project import Project, ProjectComponent, ComponentType
from ada.task import Task, TaskPriority, TaskStatus
from ada.executor import TaskExecutor, TaskExecutionRequest, TaskExecutionResult, TaskExecutionError
from ada.tools.execution.command import CommandPolicyError


class TestTaskExecutor(unittest.TestCase):
    """Test suite for TaskExecutor, TaskExecutionRequest, TaskExecutionResult, and safety boundaries."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir) / "ws"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.project = Project.create(
            name="executor-test-project",
            workspace=self.workspace,
            description="Test project for executor",
        )
        self.executor = TaskExecutor()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- Request Validation & Creation ---

    def test_request_validation(self):
        req = TaskExecutionRequest.create(command=["python", "--version"])
        self.assertEqual(req.command, ("python", "--version"))
        self.assertEqual(req.network_mode, "deny")

        with self.assertRaises(ValueError):
            TaskExecutionRequest.create(command="")

        with self.assertRaises(ValueError):
            TaskExecutionRequest.create(command=[])

        with self.assertRaises(ValueError):
            TaskExecutionRequest.create(command=["python"], timeout_seconds=-5)

        with self.assertRaises(ValueError):
            TaskExecutionRequest.create(command=["python"], network_mode="invalid_mode")

    # --- Successful Task Execution ---

    def test_execute_successful_task(self):
        script = self.workspace / "success_app.py"
        script.write_text("print('hello_task_executor')\n", encoding="utf-8")

        task = self.project.add_task(title="Run Success Script")
        task.set_status(TaskStatus.READY)

        res = self.executor.execute(
            project=self.project,
            task=task,
            request=["python", "success_app.py"],
        )

        self.assertIsInstance(res, TaskExecutionResult)
        self.assertTrue(res.success)
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(task.status, TaskStatus.COMPLETED)
        self.assertEqual(res.status, TaskStatus.COMPLETED)
        self.assertIn("hello_task_executor", res.stdout)
        self.assertFalse(res.timed_out)

    # --- Failed Task Execution ---

    def test_execute_failed_task(self):
        script = self.workspace / "fail_app.py"
        script.write_text("import sys; sys.exit(42)\n", encoding="utf-8")

        task = self.project.add_task(title="Fail Script Task")
        task.set_status(TaskStatus.READY)

        res = self.executor.execute(
            project=self.project,
            task=task,
            request=["python", "fail_app.py"],
        )

        self.assertFalse(res.success)
        self.assertEqual(res.exit_code, 42)
        self.assertEqual(task.status, TaskStatus.FAILED)
        self.assertEqual(res.status, TaskStatus.FAILED)

    # --- Timeout Handling ---

    def test_execute_task_timeout(self):
        script = self.workspace / "sleep_app.py"
        script.write_text("import time; time.sleep(5)\n", encoding="utf-8")

        task = self.project.add_task(title="Sleep Timeout Task")
        task.set_status(TaskStatus.READY)

        req = TaskExecutionRequest.create(
            command=["python", "sleep_app.py"],
            timeout_seconds=0.5,
        )

        res = self.executor.execute(
            project=self.project,
            task=task,
            request=req,
        )

        self.assertFalse(res.success)
        self.assertTrue(res.timed_out)
        self.assertEqual(task.status, TaskStatus.FAILED)
        self.assertIsNotNone(res.error)

    # --- Workspace Confinement ---

    def test_workspace_confinement_allowed(self):
        subfolder = self.workspace / "subfolder"
        subfolder.mkdir(parents=True, exist_ok=True)
        script = subfolder / "inside.py"
        script.write_text("print('inside')\n", encoding="utf-8")

        task = self.project.add_task(title="Inside Subfolder Task")
        task.set_status(TaskStatus.READY)

        req = TaskExecutionRequest.create(
            command=["python", "inside.py"],
            cwd=subfolder,
        )

        res = self.executor.execute(
            project=self.project,
            task=task,
            request=req,
        )
        self.assertTrue(res.success)

    def test_workspace_confinement_rejected_outside(self):
        outside = Path(self.tmp_dir) / "outside"
        outside.mkdir(parents=True, exist_ok=True)

        task = self.project.add_task(title="Outside Task")
        task.set_status(TaskStatus.READY)

        req = TaskExecutionRequest.create(
            command=["python", "--version"],
            cwd=outside,
        )

        with self.assertRaises(ValueError):
            self.executor.execute(
                project=self.project,
                task=task,
                request=req,
            )

        self.assertEqual(task.status, TaskStatus.FAILED)

    # --- Task Status Lifecycle & Retry Rules ---

    def test_execute_rejects_non_ready_status(self):
        task_pending = self.project.add_task(title="Pending Task")
        with self.assertRaises(ValueError):
            self.executor.execute(
                project=self.project,
                task=task_pending,
                request=["python", "--version"],
            )

        task_completed = self.project.add_task(title="Completed Task")
        task_completed.set_status(TaskStatus.READY)
        task_completed.set_status(TaskStatus.RUNNING)
        task_completed.set_status(TaskStatus.COMPLETED)
        with self.assertRaises(ValueError):
            self.executor.execute(
                project=self.project,
                task=task_completed,
                request=["python", "--version"],
            )

    def test_failed_task_retry_workflow(self):
        fail_script = self.workspace / "fail_retry.py"
        fail_script.write_text("import sys; sys.exit(1)\n", encoding="utf-8")

        success_script = self.workspace / "success_retry.py"
        success_script.write_text("print('retry_success')\n", encoding="utf-8")

        task = self.project.add_task(title="Retry Task")
        task.set_status(TaskStatus.READY)

        # 1st Attempt: Fails
        res1 = self.executor.execute(
            project=self.project,
            task=task,
            request=["python", "fail_retry.py"],
        )
        self.assertFalse(res1.success)
        self.assertEqual(task.status, TaskStatus.FAILED)

        # Immediate re-execution from FAILED status rejected!
        with self.assertRaises(ValueError):
            self.executor.execute(
                project=self.project,
                task=task,
                request=["python", "success_retry.py"],
            )

        # Explicit transition back to READY (allowed retry path)
        task.set_status(TaskStatus.READY)
        self.assertEqual(task.status, TaskStatus.READY)

        # 2nd Attempt: Succeeds
        res2 = self.executor.execute(
            project=self.project,
            task=task,
            request=["python", "success_retry.py"],
        )
        self.assertTrue(res2.success)
        self.assertEqual(task.status, TaskStatus.COMPLETED)

    # --- Policy Rejection ---

    def test_policy_rejects_shell_executables(self):
        task = self.project.add_task(title="Shell Attempt Task")
        task.set_status(TaskStatus.READY)

        res = self.executor.execute(
            project=self.project,
            task=task,
            request=["cmd.exe", "/c", "dir"],
        )

        self.assertFalse(res.success)
        self.assertEqual(task.status, TaskStatus.FAILED)
        self.assertIsNotNone(res.error)

    # --- Git Operations ---

    def test_git_execution(self):
        import subprocess
        subprocess.run(["git", "init"], cwd=self.workspace, check=True, capture_output=True)

        task = self.project.add_task(title="Git Status Task")
        task.set_status(TaskStatus.READY)

        res = self.executor.execute(
            project=self.project,
            task=task,
            request=["git", "status"],
        )

        self.assertTrue(res.success)
        self.assertEqual(task.status, TaskStatus.COMPLETED)

    # --- Serialization ---

    def test_result_serialization_roundtrip(self):
        script = self.workspace / "roundtrip.py"
        script.write_text("print('roundtrip')\n", encoding="utf-8")

        task = self.project.add_task(title="Serialization Task")
        task.set_status(TaskStatus.READY)

        res = self.executor.execute(
            project=self.project,
            task=task,
            request=["python", "roundtrip.py"],
        )

        data = res.to_dict()
        self.assertIsInstance(data, dict)
        self.assertEqual(data["task_id"], task.task_id)
        self.assertEqual(data["success"], True)

        restored_res = TaskExecutionResult.from_dict(data)
        self.assertEqual(restored_res.task_id, res.task_id)
        self.assertEqual(restored_res.success, res.success)
        self.assertEqual(restored_res.status, res.status)
        self.assertEqual(restored_res.exit_code, res.exit_code)

    # --- Purity Structural Test (No Direct Subprocess) ---

    def test_no_direct_subprocess_in_executor(self):
        import ada.executor as executor_mod

        src = inspect.getsource(executor_mod)

        forbidden_patterns = [
            "subprocess.run",
            "subprocess.Popen",
            "os.system",
            "shell=True",
            "CreateProcess",
            "ctypes",
        ]

        for pattern in forbidden_patterns:
            self.assertNotIn(
                pattern,
                src,
                f"Forbidden direct execution pattern '{pattern}' found in ada/executor.py! Must delegate to CommandSpec / execute_command / GitTool.",
            )


if __name__ == "__main__":
    unittest.main()
