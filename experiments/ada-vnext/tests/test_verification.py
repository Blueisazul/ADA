from ada_vnext.execution.sandbox import TaskExecutor, CancellationSignal
from ada_vnext.service.runtime import ProjectOrchestrator, ServiceStatus
from ada_vnext.core.models import Plan
"""
ADA vNext — Verification Engine Unit Tests
"""

import unittest
import tempfile
import sys
import os

from ada_vnext.core.models import Project, TaskStatus
from ada_vnext.verification.engine import (
    VerificationEngine, VerificationSpec, FileExistsCheck, FileContainsCheck, CommandCheck, VerificationStatus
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
