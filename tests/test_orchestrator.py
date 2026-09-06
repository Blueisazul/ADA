"""Tests for ADA Project Orchestrator (Phase 11.6)."""

import unittest
import tempfile
import shutil
import inspect
import time
import subprocess
from pathlib import Path

from ada.project import Project, ComponentType
from ada.task import Task, TaskPriority, TaskStatus
from ada.planner import Planner, Plan
from ada.executor import TaskExecutor, TaskExecutionResult
from ada.verification import (
    VerificationEngine,
    VerificationResult,
    VerificationSpec,
    ExecutionCheck,
    FileExistsCheck,
    FileContainsCheck,
)
from ada.orchestrator import (
    ProjectOrchestrator,
    OrchestratorConfig,
    OrchestrationResult,
    OrchestrationStatus,
)


class TestProjectOrchestrator(unittest.TestCase):
    """Exhaustive test suite for ProjectOrchestrator, DAG scheduling, parallelism, fail-fast, and cancellation."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir) / "ws"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.project = Project.create(
            name="orchestrator-test-project",
            workspace=self.workspace,
            description="Test project for orchestrator",
        )
        self.executor = TaskExecutor()
        self.verifier = VerificationEngine(executor=self.executor)
        self.orchestrator = ProjectOrchestrator(
            executor=self.executor,
            verifier=self.verifier,
            config=OrchestratorConfig(max_concurrency=2, fail_fast=True, auto_verify=True),
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- Models & Serialization ---

    def test_orchestration_status_parsing(self):
        self.assertEqual(OrchestrationStatus.from_str("completed"), OrchestrationStatus.COMPLETED)
        self.assertEqual(OrchestrationStatus.from_str("FAILED"), OrchestrationStatus.FAILED)
        self.assertEqual(OrchestrationStatus.from_str("cancelled"), OrchestrationStatus.CANCELLED)

        with self.assertRaises(ValueError):
            OrchestrationStatus.from_str("INVALID_STATUS")

    def test_orchestration_result_serialization_roundtrip(self):
        t1 = self.project.add_task(title="Task 1")
        plan = Plan.create(project_id=self.project.project_id, objective="Test", task_ids=[t1.task_id])

        res = OrchestrationResult(
            project_id=self.project.project_id,
            plan_id=plan.plan_id,
            status=OrchestrationStatus.COMPLETED,
            started_at="2026-09-05T00:00:00+00:00",
            finished_at="2026-09-05T00:00:01+00:00",
            duration_ms=1000,
            task_results={},
            verification_results={},
            completed_task_ids=[t1.task_id],
            failed_task_ids=[],
            blocked_task_ids=[],
            cancelled_task_ids=[],
        )

        data = res.to_dict()
        restored = OrchestrationResult.from_dict(data)
        self.assertEqual(restored.project_id, res.project_id)
        self.assertEqual(restored.plan_id, res.plan_id)
        self.assertEqual(restored.status, OrchestrationStatus.COMPLETED)
        self.assertEqual(restored.completed_task_ids, [t1.task_id])

    # --- DAG Execution Scenarios ---

    def test_single_task_execution(self):
        s1 = self.workspace / "t1.py"
        s1.write_text("print('task1_ok')\n", encoding="utf-8")

        t1 = self.project.add_task(title="Single Task")
        plan = Plan.create(project_id=self.project.project_id, objective="Single Task Plan", task_ids=[t1.task_id])

        res = self.orchestrator.run(
            project=self.project,
            plan=plan,
            task_commands={t1.task_id: ["python", "t1.py"]},
        )

        self.assertEqual(res.status, OrchestrationStatus.COMPLETED)
        self.assertEqual(res.completed_task_ids, [t1.task_id])
        self.assertEqual(t1.status, TaskStatus.COMPLETED)

    def test_linear_chain_dag_execution(self):
        # A -> B -> C
        s1 = self.workspace / "s1.py"
        s1.write_text("import pathlib; pathlib.Path('f1.txt').write_text('1')\n", encoding="utf-8")

        s2 = self.workspace / "s2.py"
        s2.write_text("import pathlib; pathlib.Path('f2.txt').write_text('2')\n", encoding="utf-8")

        s3 = self.workspace / "s3.py"
        s3.write_text("import pathlib; pathlib.Path('f3.txt').write_text('3')\n", encoding="utf-8")

        t_a = self.project.add_task(title="Task A")
        t_b = self.project.add_task(title="Task B")
        t_c = self.project.add_task(title="Task C")

        self.project.add_task_dependency(t_b.task_id, t_a.task_id)
        self.project.add_task_dependency(t_c.task_id, t_b.task_id)

        plan = Plan.create(project_id=self.project.project_id, objective="Linear Plan", task_ids=[t_a.task_id, t_b.task_id, t_c.task_id])

        res = self.orchestrator.run(
            project=self.project,
            plan=plan,
            task_commands={
                t_a.task_id: ["python", "s1.py"],
                t_b.task_id: ["python", "s2.py"],
                t_c.task_id: ["python", "s3.py"],
            },
        )

        self.assertEqual(res.status, OrchestrationStatus.COMPLETED)
        self.assertEqual(len(res.completed_task_ids), 3)
        self.assertTrue((self.workspace / "f1.txt").exists())
        self.assertTrue((self.workspace / "f2.txt").exists())
        self.assertTrue((self.workspace / "f3.txt").exists())

    def test_branching_dag_execution(self):
        # A -> B, A -> C, B & C -> D
        sa = self.workspace / "sa.py"
        sa.write_text("print('A')\n", encoding="utf-8")
        sb = self.workspace / "sb.py"
        sb.write_text("print('B')\n", encoding="utf-8")
        sc = self.workspace / "sc.py"
        sc.write_text("print('C')\n", encoding="utf-8")
        sd = self.workspace / "sd.py"
        sd.write_text("print('D')\n", encoding="utf-8")

        t_a = self.project.add_task(title="Task A")
        t_b = self.project.add_task(title="Task B")
        t_c = self.project.add_task(title="Task C")
        t_d = self.project.add_task(title="Task D")

        self.project.add_task_dependency(t_b.task_id, t_a.task_id)
        self.project.add_task_dependency(t_c.task_id, t_a.task_id)
        self.project.add_task_dependency(t_d.task_id, t_b.task_id)
        self.project.add_task_dependency(t_d.task_id, t_c.task_id)

        plan = Plan.create(project_id=self.project.project_id, objective="Diamond Plan", task_ids=[t_a.task_id, t_b.task_id, t_c.task_id, t_d.task_id])

        res = self.orchestrator.run(
            project=self.project,
            plan=plan,
            task_commands={
                t_a.task_id: ["python", "sa.py"],
                t_b.task_id: ["python", "sb.py"],
                t_c.task_id: ["python", "sc.py"],
                t_d.task_id: ["python", "sd.py"],
            },
        )

        self.assertEqual(res.status, OrchestrationStatus.COMPLETED)
        self.assertEqual(len(res.completed_task_ids), 4)

    def test_multiple_dependencies_gating(self):
        # Task D depends on A, B, and C
        sa = self.workspace / "m_a.py"
        sa.write_text("print('A')\n", encoding="utf-8")
        sb = self.workspace / "m_b.py"
        sb.write_text("print('B')\n", encoding="utf-8")
        sc = self.workspace / "m_c.py"
        sc.write_text("print('C')\n", encoding="utf-8")
        sd = self.workspace / "m_d.py"
        sd.write_text("print('D')\n", encoding="utf-8")

        t_a = self.project.add_task(title="Task A")
        t_b = self.project.add_task(title="Task B")
        t_c = self.project.add_task(title="Task C")
        t_d = self.project.add_task(title="Task D")

        self.project.add_task_dependency(t_d.task_id, t_a.task_id)
        self.project.add_task_dependency(t_d.task_id, t_b.task_id)
        self.project.add_task_dependency(t_d.task_id, t_c.task_id)

        plan = Plan.create(project_id=self.project.project_id, objective="Multi Dep Plan", task_ids=[t_a.task_id, t_b.task_id, t_c.task_id, t_d.task_id])

        res = self.orchestrator.run(
            project=self.project,
            plan=plan,
            task_commands={
                t_a.task_id: ["python", "m_a.py"],
                t_b.task_id: ["python", "m_b.py"],
                t_c.task_id: ["python", "m_c.py"],
                t_d.task_id: ["python", "m_d.py"],
            },
        )

        self.assertEqual(res.status, OrchestrationStatus.COMPLETED)
        self.assertEqual(len(res.completed_task_ids), 4)

    # --- Execution + Verification Reconciliation ---

    def test_execution_pass_verification_fail_blocks_dependents(self):
        # Program exits 0 BUT expected artifact missing -> Verification FAILED -> Dependent tasks BLOCKED!
        s_noop = self.workspace / "noop.py"
        s_noop.write_text("print('noop')\n", encoding="utf-8")

        s_dep = self.workspace / "dep.py"
        s_dep.write_text("print('dep')\n", encoding="utf-8")

        t1 = self.project.add_task(title="Noop Build Task")
        t2 = self.project.add_task(title="Dependent Task")
        self.project.add_task_dependency(t2.task_id, t1.task_id)

        plan = Plan.create(project_id=self.project.project_id, objective="Verif Fail Plan", task_ids=[t1.task_id, t2.task_id])

        spec = VerificationSpec(checks=[FileExistsCheck("missing_output.txt")])

        res = self.orchestrator.run(
            project=self.project,
            plan=plan,
            task_commands={
                t1.task_id: ["python", "noop.py"],
                t2.task_id: ["python", "dep.py"],
            },
            verification_specs={t1.task_id: spec},
        )

        self.assertEqual(res.status, OrchestrationStatus.FAILED)
        self.assertIn(t1.task_id, res.failed_task_ids)
        self.assertIn(t2.task_id, res.blocked_task_ids)

    # --- Concurrency Controls ---

    def test_sequential_execution_max_concurrency_1(self):
        seq_orch = ProjectOrchestrator(
            executor=self.executor,
            verifier=self.verifier,
            config=OrchestratorConfig(max_concurrency=1, fail_fast=True),
        )

        s1 = self.workspace / "p1.py"
        s1.write_text("print('p1')\n", encoding="utf-8")
        s2 = self.workspace / "p2.py"
        s2.write_text("print('p2')\n", encoding="utf-8")

        t1 = self.project.add_task(title="Task 1", priority=TaskPriority.HIGH)
        t2 = self.project.add_task(title="Task 2", priority=TaskPriority.LOW)

        plan = Plan.create(project_id=self.project.project_id, objective="Seq Plan", task_ids=[t1.task_id, t2.task_id])

        res = seq_orch.run(
            project=self.project,
            plan=plan,
            task_commands={
                t1.task_id: ["python", "p1.py"],
                t2.task_id: ["python", "p2.py"],
            },
        )

        self.assertEqual(res.status, OrchestrationStatus.COMPLETED)
        self.assertEqual(res.completed_task_ids, [t1.task_id, t2.task_id])

    def test_parallel_independent_tasks(self):
        # Two independent long tasks run in parallel
        s1 = self.workspace / "par1.py"
        s1.write_text("import time; time.sleep(0.3)\n", encoding="utf-8")

        s2 = self.workspace / "par2.py"
        s2.write_text("import time; time.sleep(0.3)\n", encoding="utf-8")

        t1 = self.project.add_task(title="Par Task 1")
        t2 = self.project.add_task(title="Par Task 2")

        plan = Plan.create(project_id=self.project.project_id, objective="Parallel Plan", task_ids=[t1.task_id, t2.task_id])

        start_t = time.monotonic()
        res = self.orchestrator.run(
            project=self.project,
            plan=plan,
            task_commands={
                t1.task_id: ["python", "par1.py"],
                t2.task_id: ["python", "par2.py"],
            },
        )
        elapsed = time.monotonic() - start_t

        self.assertEqual(res.status, OrchestrationStatus.COMPLETED)
        # Bounded parallel time should be significantly less than sequential sum (~0.6s)
        self.assertLess(elapsed, 0.85)

    # --- Fail-Fast vs Fail-Continue ---

    def test_fail_fast_true_blocks_unstarted_tasks(self):
        s_fail = self.workspace / "fail.py"
        s_fail.write_text("import sys; sys.exit(1)\n", encoding="utf-8")

        s_ok = self.workspace / "ok.py"
        s_ok.write_text("print('ok')\n", encoding="utf-8")

        t1 = self.project.add_task(title="Failing Task")
        t2 = self.project.add_task(title="Independent Task 2")
        t3 = self.project.add_task(title="Dependent Task 3")
        self.project.add_task_dependency(t3.task_id, t1.task_id)

        plan = Plan.create(project_id=self.project.project_id, objective="Fail Fast Plan", task_ids=[t1.task_id, t2.task_id, t3.task_id])

        res = self.orchestrator.run(
            project=self.project,
            plan=plan,
            task_commands={
                t1.task_id: ["python", "fail.py"],
                t2.task_id: ["python", "ok.py"],
                t3.task_id: ["python", "ok.py"],
            },
        )

        self.assertEqual(res.status, OrchestrationStatus.FAILED)
        self.assertIn(t1.task_id, res.failed_task_ids)

    def test_fail_fast_false_allows_independent_branches(self):
        orch_continue = ProjectOrchestrator(
            executor=self.executor,
            verifier=self.verifier,
            config=OrchestratorConfig(max_concurrency=2, fail_fast=False),
        )

        s_fail = self.workspace / "fail2.py"
        s_fail.write_text("import sys; sys.exit(1)\n", encoding="utf-8")

        s_ok = self.workspace / "ok2.py"
        s_ok.write_text("print('ok2')\n", encoding="utf-8")

        t1 = self.project.add_task(title="Failing Branch A")
        t2 = self.project.add_task(title="Independent Branch B")
        t3 = self.project.add_task(title="Dependent on A")
        self.project.add_task_dependency(t3.task_id, t1.task_id)

        plan = Plan.create(project_id=self.project.project_id, objective="Fail Continue Plan", task_ids=[t1.task_id, t2.task_id, t3.task_id])

        res = orch_continue.run(
            project=self.project,
            plan=plan,
            task_commands={
                t1.task_id: ["python", "fail2.py"],
                t2.task_id: ["python", "ok2.py"],
                t3.task_id: ["python", "ok2.py"],
            },
        )

        self.assertEqual(res.status, OrchestrationStatus.FAILED)
        self.assertIn(t1.task_id, res.failed_task_ids)
        self.assertIn(t2.task_id, res.completed_task_ids)
        self.assertIn(t3.task_id, res.blocked_task_ids)

    # --- Cancellation ---

    def test_cancellation_flags_orch_cancelled(self):
        t1 = self.project.add_task(title="Task 1")
        plan = Plan.create(project_id=self.project.project_id, objective="Cancel Plan", task_ids=[t1.task_id])

        self.orchestrator.cancel()
        res = self.orchestrator.run(project=self.project, plan=plan)

        self.assertEqual(res.status, OrchestrationStatus.CANCELLED)
        self.assertIn(t1.task_id, res.cancelled_task_ids)

    # --- Security & Policy Preservation ---

    def test_disallowed_shell_executables_blocked(self):
        t1 = self.project.add_task(title="Shell Attempt Task")
        plan = Plan.create(project_id=self.project.project_id, objective="Shell Block Plan", task_ids=[t1.task_id])

        res = self.orchestrator.run(
            project=self.project,
            plan=plan,
            task_commands={t1.task_id: ["cmd.exe", "/c", "dir"]},
        )

        self.assertEqual(res.status, OrchestrationStatus.FAILED)
        self.assertIn(t1.task_id, res.failed_task_ids)

    def test_destructive_git_blocked(self):
        subprocess.run(["git", "init"], cwd=self.workspace, check=True, capture_output=True)

        t1 = self.project.add_task(title="Git Destructive Task")
        plan = Plan.create(project_id=self.project.project_id, objective="Git Block Plan", task_ids=[t1.task_id])

        res = self.orchestrator.run(
            project=self.project,
            plan=plan,
            task_commands={t1.task_id: ["git", "clean", "-fdx"]},
        )

        self.assertEqual(res.status, OrchestrationStatus.FAILED)
        self.assertIn(t1.task_id, res.failed_task_ids)

    # --- End-to-End Integration ---

    def test_end_to_end_project_planner_orchestrator_flow(self):
        proj = Project.create(name="e2e-project", workspace=self.workspace)
        comp_fe = proj.add_component("frontend", ComponentType.FRONTEND, "src/fe")
        comp_be = proj.add_component("backend", ComponentType.BACKEND, "src/be")

        planner = Planner()
        plan = planner.create_plan(proj, objective="Crear una aplicación web de inventario")

        for tid in plan.task_ids:
            script_path = self.workspace / f"{tid}.py"
            script_path.write_text(f"print('executing_{tid}')\n", encoding="utf-8")

        task_cmds = {tid: ["python", f"{tid}.py"] for tid in plan.task_ids}

        res = self.orchestrator.run(
            project=proj,
            plan=plan,
            task_commands=task_cmds,
        )

        self.assertEqual(res.status, OrchestrationStatus.COMPLETED)
        self.assertEqual(len(res.completed_task_ids), len(plan.task_ids))

    # --- Purity Structural Test (No Direct Subprocess) ---

    def test_no_direct_subprocess_in_orchestrator(self):
        import ada.orchestrator as orch_mod

        src = inspect.getsource(orch_mod)

        forbidden_patterns = [
            "subprocess.run",
            "subprocess.Popen",
            "os.system",
            "shell=True",
            "os.popen",
            "eval(",
            "exec(",
            "CreateProcess",
            "ctypes",
        ]

        for pattern in forbidden_patterns:
            self.assertNotIn(
                pattern,
                src,
                f"Forbidden execution pattern '{pattern}' found in ada/orchestrator.py! ProjectOrchestrator must not execute low-level process functions directly.",
            )


if __name__ == "__main__":
    unittest.main()
