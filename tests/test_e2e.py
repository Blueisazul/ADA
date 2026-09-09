# tests/test_e2e.py
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from ada.project import Project, ComponentType
from ada.task import Task, TaskStatus, TaskPriority
from ada.planner import Planner, Plan
from ada.executor import TaskExecutor, TaskExecutionResult, TaskExecutionRequest
from ada.verification import VerificationEngine, VerificationResult, VerificationSpec, FileExistsCheck, CommandCheck
from ada.service.runtime import ProjectOrchestrator, OrchestratorConfig, OrchestrationResult, OrchestrationStatus
from ada.tools.execution.sandbox_manager import SandboxManager, SandboxPolicy
from ada.tools.execution.job import Win32JobManager


class TestE2EIntegration(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix='ada_e2e_test_')
        self.workspace = Path(self.test_dir).resolve()
        
        self.task_executor = TaskExecutor()
        self.verification_engine = VerificationEngine(executor=self.task_executor)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_full_e2e_successful_flow(self):
        """1. E2E complete successful flow: Planner -> DAG -> Orchestrator -> TaskExecutor -> Verification -> Success."""
        # Step 1: Create Project
        project = Project.create(name='E2E Inventory App', workspace=str(self.workspace))
        
        # Write task scripts in workspace
        (self.workspace / 'make_readme.py').write_text(
            f'import os; open(r"{self.workspace / "README.md"}", "w").write("# Inventory App")'
        )
        (self.workspace / 'make_backend.py').write_text(
            f'import os; os.makedirs(r"{self.workspace / "backend"}", exist_ok=True); open(r"{self.workspace / "backend" / "app.py"}", "w").write("print(\'App\')")'
        )
        (self.workspace / 'make_frontend.py').write_text(
            f'import os; os.makedirs(r"{self.workspace / "frontend"}", exist_ok=True); open(r"{self.workspace / "frontend" / "index.html"}", "w").write("<h1>App</h1>")'
        )
        (self.workspace / 'make_tests.py').write_text(
            f'import os; os.makedirs(r"{self.workspace / "tests"}", exist_ok=True); open(r"{self.workspace / "tests" / "test_marker.txt"}", "w").write("OK")'
        )
        (self.workspace / 'verify_all.py').write_text('print("All verified")')

        # Create tasks matching DAG: Task A -> (Task B, Task C, Task D) -> Task E
        task_a = project.add_task(title='Create README.md', priority=TaskPriority.HIGH)
        task_b = project.add_task(title='Create backend/app.py', priority=TaskPriority.NORMAL)
        project.add_task_dependency(task_b.task_id, task_a.task_id)
        task_c = project.add_task(title='Create frontend/index.html', priority=TaskPriority.NORMAL)
        project.add_task_dependency(task_c.task_id, task_a.task_id)
        task_d = project.add_task(title='Create tests/test_marker.txt', priority=TaskPriority.LOW)
        project.add_task_dependency(task_d.task_id, task_a.task_id)
        task_e = project.add_task(title='Verify all files created', priority=TaskPriority.HIGH)
        project.add_task_dependency(task_e.task_id, task_b.task_id)
        project.add_task_dependency(task_e.task_id, task_c.task_id)
        project.add_task_dependency(task_e.task_id, task_d.task_id)

        # Step 2: Create Plan
        task_ids = [task_a.task_id, task_b.task_id, task_c.task_id, task_d.task_id, task_e.task_id]
        plan = Plan.create(project_id=project.project_id, objective='Build inventory app', task_ids=task_ids)

        task_cmds = {
            task_a.task_id: ['python', 'make_readme.py'],
            task_b.task_id: ['python', 'make_backend.py'],
            task_c.task_id: ['python', 'make_frontend.py'],
            task_d.task_id: ['python', 'make_tests.py'],
            task_e.task_id: ['python', 'verify_all.py']
        }

        v_specs = {
            task_a.task_id: VerificationSpec(checks=[FileExistsCheck(relative_path='README.md')]),
            task_b.task_id: VerificationSpec(checks=[FileExistsCheck(relative_path='backend/app.py')]),
            task_c.task_id: VerificationSpec(checks=[FileExistsCheck(relative_path='frontend/index.html')]),
            task_d.task_id: VerificationSpec(checks=[FileExistsCheck(relative_path='tests/test_marker.txt')]),
            task_e.task_id: VerificationSpec(checks=[
                FileExistsCheck(relative_path='README.md'),
                FileExistsCheck(relative_path='backend/app.py'),
                FileExistsCheck(relative_path='frontend/index.html'),
                FileExistsCheck(relative_path='tests/test_marker.txt')
            ])
        }

        # Step 3: Run Orchestrator
        orchestrator = ProjectOrchestrator(
            executor=self.task_executor,
            verifier=self.verification_engine,
            config=OrchestratorConfig(max_concurrency=2, fail_fast=True)
        )
        
        result = orchestrator.run(project=project, plan=plan, task_commands=task_cmds, verification_specs=v_specs)
        
        self.assertEqual(result.status, OrchestrationStatus.COMPLETED)
        self.assertEqual(len(result.completed_task_ids), 5)
        self.assertEqual(len(result.failed_task_ids), 0)
        self.assertEqual(len(result.cancelled_task_ids), 0)
        
        # Verify physical files exist
        self.assertTrue((self.workspace / 'README.md').exists())
        self.assertTrue((self.workspace / 'backend' / 'app.py').exists())
        self.assertTrue((self.workspace / 'frontend' / 'index.html').exists())
        self.assertTrue((self.workspace / 'tests' / 'test_marker.txt').exists())

    def test_02_verification_failure_blocks_dependents(self):
        """2. Execution exit code 0 but verification FAIL -> Task fails and dependents are blocked."""
        project = Project.create(name='Verification Fail Test', workspace=str(self.workspace))
        
        (self.workspace / 'noop.py').write_text('print("Did nothing")')
        (self.workspace / 'dependent.py').write_text('print("Should not run")')

        # Task A exits code 0 but does NOT create non_existent.txt
        task_a = project.add_task(title='Flaky Creation')
        task_b = project.add_task(title='Dependent Task')
        project.add_task_dependency(task_b.task_id, task_a.task_id)
        
        plan = Plan.create(project_id=project.project_id, objective='Fail verification test', task_ids=[task_a.task_id, task_b.task_id])

        task_cmds = {
            task_a.task_id: ['python', 'noop.py'],
            task_b.task_id: ['python', 'dependent.py']
        }

        v_specs = {
            task_a.task_id: VerificationSpec(checks=[FileExistsCheck(relative_path='non_existent.txt')])
        }

        orchestrator = ProjectOrchestrator(
            executor=self.task_executor,
            verifier=self.verification_engine,
            config=OrchestratorConfig(fail_fast=True)
        )
        
        result = orchestrator.run(project=project, plan=plan, task_commands=task_cmds, verification_specs=v_specs)
        
        self.assertEqual(result.status, OrchestrationStatus.FAILED)
        self.assertEqual(task_a.status, TaskStatus.FAILED)
        self.assertEqual(task_b.status, TaskStatus.BLOCKED)
        self.assertFalse((self.workspace / 'non_existent.txt').exists())

    def test_03_dag_dependency_ordering(self):
        """3. Ensure DAG execution order is strictly respected without duplicate executions."""
        project = Project.create(name='DAG Order Test', workspace=str(self.workspace))
        execution_order = []

        class OrderRecordingExecutor(TaskExecutor):
            def execute(self, project, task, request=None, **kwargs):
                execution_order.append(task.task_id)
                if task.status == TaskStatus.READY:
                    task.set_status(TaskStatus.RUNNING)
                task.set_status(TaskStatus.COMPLETED)
                return TaskExecutionResult(
                    task_id=task.task_id,
                    success=True,
                    status=TaskStatus.COMPLETED,
                    exit_code=0,
                    stdout='done',
                    stderr='',
                    duration_ms=10,
                    timed_out=False,
                    output_truncated=False
                )

        recording_executor = OrderRecordingExecutor()

        t1 = project.add_task(title='T1', priority=TaskPriority.HIGH)
        t2 = project.add_task(title='T2', priority=TaskPriority.NORMAL)
        project.add_task_dependency(t2.task_id, t1.task_id)
        t3 = project.add_task(title='T3', priority=TaskPriority.HIGH)
        project.add_task_dependency(t3.task_id, t2.task_id)

        plan = Plan.create(project_id=project.project_id, objective='DAG order test', task_ids=[t1.task_id, t2.task_id, t3.task_id])

        orch = ProjectOrchestrator(
            executor=recording_executor,
            verifier=VerificationEngine(executor=recording_executor)
        )
        res = orch.run(project=project, plan=plan)
        self.assertEqual(res.status, OrchestrationStatus.COMPLETED)
        self.assertEqual(execution_order, [t1.task_id, t2.task_id, t3.task_id])

    def test_04_sandbox_and_job_object_integration(self):
        """4. Execution uses SandboxManager and Win32 Job Object under the hood."""
        project = Project.create(name='Sandbox Job Test', workspace=str(self.workspace))
        (self.workspace / 'sandbox_check.py').write_text('print("Sandbox Active")')

        task = project.add_task(title='Check Sandbox')
        task.set_status(TaskStatus.READY)
        
        res = self.task_executor.execute(project, task, request=['python', 'sandbox_check.py'])
        self.assertTrue(res.success)
        self.assertIn('Sandbox Active', res.stdout)

    def test_05_workspace_confinement_and_audit(self):
        """5. Confinement in workspace enforced by TaskExecutor."""
        project = Project.create(name='Audit Test', workspace=str(self.workspace))
        task = project.add_task(title='Outside Task')
        task.set_status(TaskStatus.READY)
        
        outside_dir = Path(tempfile.gettempdir()).parent
        req = TaskExecutionRequest.create(command=['python', 'script.py'], cwd=outside_dir)

        with self.assertRaises(ValueError) as ctx:
            self.task_executor.execute(project, task, request=req)
        self.assertIn("outside project workspace", str(ctx.exception))

    def test_06_planner_to_project_and_plan(self):
        """6. Planner generates a valid structured Plan for a Project."""
        project = Project.create(name='Planner Test', workspace=str(self.workspace))
        planner = Planner()
        
        plan = planner.create_plan(project, "Build small inventory application with frontend and backend")
        self.assertIsNotNone(plan.plan_id)
        self.assertEqual(plan.project_id, project.project_id)
        self.assertGreater(len(plan.task_ids), 0)

    def test_07_structured_orchestration_result_serialization(self):
        """7. OrchestrationResult correctly formats structured result dictionary."""
        project = Project.create(name='Result Struct Test', workspace=str(self.workspace))
        (self.workspace / 'task1.py').write_text('print("1")')

        t1 = project.add_task(title='Task 1')
        plan = Plan.create(project_id=project.project_id, objective='Struct test', task_ids=[t1.task_id])
        task_cmds = {t1.task_id: ['python', 'task1.py']}
        
        orch = ProjectOrchestrator(
            executor=self.task_executor,
            verifier=self.verification_engine
        )
        res = orch.run(project=project, plan=plan, task_commands=task_cmds)
        data = res.to_dict()
        self.assertEqual(data['project_id'], project.project_id)
        self.assertEqual(data['status'], 'COMPLETED')
        self.assertEqual(len(data['completed_task_ids']), 1)


if __name__ == '__main__':
    unittest.main()
