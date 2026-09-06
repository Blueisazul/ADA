"""Tests for ADA Task Model (Phase 11.2)."""

import unittest
from datetime import datetime, timezone
import tempfile
import shutil

from ada.project import Project, ProjectComponent, ComponentType
from ada.task import Task, TaskPriority, TaskStatus


class TestTaskModel(unittest.TestCase):
    """Test suite for Task, TaskStatus, TaskPriority, and Project integration."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.project = Project.create(
            name="test-project",
            workspace=self.tmp_dir,
            description="Test project for task model",
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- Identity & Creation ---

    def test_task_creation_valid(self):
        task = Task.create(
            project_id=self.project.project_id,
            title="Implement REST API",
            description="Create endpoints for user management",
            priority=TaskPriority.HIGH,
        )
        self.assertTrue(task.task_id.startswith("task_"))
        self.assertEqual(task.project_id, self.project.project_id)
        self.assertEqual(task.title, "Implement REST API")
        self.assertEqual(task.description, "Create endpoints for user management")
        self.assertEqual(task.status, TaskStatus.PENDING)
        self.assertEqual(task.priority, TaskPriority.HIGH)
        self.assertEqual(task.dependencies, ())
        self.assertIsNone(task.component_id)
        self.assertIsNotNone(task.created_at)
        self.assertEqual(task.created_at, task.updated_at)

    def test_task_creation_requires_title(self):
        with self.assertRaises(ValueError):
            Task.create(
                project_id=self.project.project_id,
                title="",
            )
        with self.assertRaises(ValueError):
            Task.create(
                project_id=self.project.project_id,
                title="   ",
            )

    def test_task_creation_requires_project_id(self):
        with self.assertRaises(ValueError):
            Task.create(
                project_id="",
                title="Valid Title",
            )

    def test_task_id_uniqueness(self):
        task1 = Task.create(project_id=self.project.project_id, title="Task 1")
        task2 = Task.create(project_id=self.project.project_id, title="Task 2")
        self.assertNotEqual(task1.task_id, task2.task_id)

    # --- Immutability ---

    def test_task_immutability_identity_fields(self):
        task = Task.create(project_id=self.project.project_id, title="Task Immutability")

        with self.assertRaises(AttributeError):
            task.task_id = "task_custom"

        with self.assertRaises(AttributeError):
            task.project_id = "proj_custom"

        with self.assertRaises(AttributeError):
            task.created_at = datetime.now(timezone.utc)

    # --- Priority & Parsing ---

    def test_priority_values_and_parsing(self):
        self.assertEqual(TaskPriority.from_str("low"), TaskPriority.LOW)
        self.assertEqual(TaskPriority.from_str("NORMAL"), TaskPriority.NORMAL)
        self.assertEqual(TaskPriority.from_str("High"), TaskPriority.HIGH)
        self.assertEqual(TaskPriority.from_str("CRITICAL"), TaskPriority.CRITICAL)

        with self.assertRaises(ValueError):
            TaskPriority.from_str("INVALID")

    # --- Status Transitions ---

    def test_status_values_and_parsing(self):
        self.assertEqual(TaskStatus.from_str("pending"), TaskStatus.PENDING)
        self.assertEqual(TaskStatus.from_str("READY"), TaskStatus.READY)
        self.assertEqual(TaskStatus.from_str("Running"), TaskStatus.RUNNING)
        self.assertEqual(TaskStatus.from_str("BLOCKED"), TaskStatus.BLOCKED)
        self.assertEqual(TaskStatus.from_str("completed"), TaskStatus.COMPLETED)
        self.assertEqual(TaskStatus.from_str("FAILED"), TaskStatus.FAILED)
        self.assertEqual(TaskStatus.from_str("cancelled"), TaskStatus.CANCELLED)

        with self.assertRaises(ValueError):
            TaskStatus.from_str("UNKNOWN")

    def test_valid_status_transitions(self):
        task = Task.create(project_id=self.project.project_id, title="Task Flow")
        initial_updated_at = task.updated_at

        # PENDING -> READY
        task.set_status(TaskStatus.READY)
        self.assertEqual(task.status, TaskStatus.READY)
        self.assertGreaterEqual(task.updated_at, initial_updated_at)

        # READY -> RUNNING
        task.set_status(TaskStatus.RUNNING)
        self.assertEqual(task.status, TaskStatus.RUNNING)

        # RUNNING -> BLOCKED
        task.set_status(TaskStatus.BLOCKED)
        self.assertEqual(task.status, TaskStatus.BLOCKED)

        # BLOCKED -> READY
        task.set_status(TaskStatus.READY)
        self.assertEqual(task.status, TaskStatus.READY)

        # READY -> RUNNING
        task.set_status(TaskStatus.RUNNING)

        # RUNNING -> COMPLETED
        task.set_status(TaskStatus.COMPLETED)
        self.assertEqual(task.status, TaskStatus.COMPLETED)

    def test_invalid_status_transitions(self):
        task = Task.create(project_id=self.project.project_id, title="Task Invalid Flow")

        # PENDING -> COMPLETED (invalid direct jump)
        with self.assertRaises(ValueError):
            task.set_status(TaskStatus.COMPLETED)

        # Set to READY then RUNNING then COMPLETED
        task.set_status(TaskStatus.READY)
        task.set_status(TaskStatus.RUNNING)
        task.set_status(TaskStatus.COMPLETED)

        # COMPLETED is terminal -> cannot transition to RUNNING
        with self.assertRaises(ValueError):
            task.set_status(TaskStatus.RUNNING)

    def test_cancellation_transitions(self):
        task1 = Task.create(project_id=self.project.project_id, title="Cancel PENDING")
        task1.set_status(TaskStatus.CANCELLED)
        self.assertEqual(task1.status, TaskStatus.CANCELLED)

        task2 = Task.create(project_id=self.project.project_id, title="Cancel READY")
        task2.set_status(TaskStatus.READY)
        task2.set_status(TaskStatus.CANCELLED)
        self.assertEqual(task2.status, TaskStatus.CANCELLED)

        task3 = Task.create(project_id=self.project.project_id, title="Cancel RUNNING")
        task3.set_status(TaskStatus.READY)
        task3.set_status(TaskStatus.RUNNING)
        task3.set_status(TaskStatus.CANCELLED)
        self.assertEqual(task3.status, TaskStatus.CANCELLED)

        # CANCELLED is terminal
        with self.assertRaises(ValueError):
            task3.set_status(TaskStatus.READY)

    def test_recovery_from_failed(self):
        task = Task.create(project_id=self.project.project_id, title="Recovery Task")
        task.set_status(TaskStatus.READY)
        task.set_status(TaskStatus.RUNNING)
        task.set_status(TaskStatus.FAILED)
        self.assertEqual(task.status, TaskStatus.FAILED)

        # FAILED -> READY (retry flow allowed)
        task.set_status(TaskStatus.READY)
        self.assertEqual(task.status, TaskStatus.READY)

    # --- Dependencies ---

    def test_add_dependency(self):
        task_a = Task.create(project_id=self.project.project_id, title="Task A")
        task_b = Task.create(project_id=self.project.project_id, title="Task B")

        task_b.add_dependency(task_a.task_id)
        self.assertIn(task_a.task_id, task_b.dependencies)

    def test_self_dependency_rejected(self):
        task_a = Task.create(project_id=self.project.project_id, title="Task A")
        with self.assertRaises(ValueError):
            task_a.add_dependency(task_a.task_id)

    def test_duplicate_dependency_ignored(self):
        task_a = Task.create(project_id=self.project.project_id, title="Task A")
        task_b = Task.create(project_id=self.project.project_id, title="Task B")

        task_b.add_dependency(task_a.task_id)
        task_b.add_dependency(task_a.task_id)  # second add
        self.assertEqual(len(task_b.dependencies), 1)

    # --- Project Integration & Cycle Validation ---

    def test_project_add_task_and_retrieval(self):
        t1 = self.project.add_task(
            title="Create DB Schema",
            description="PostgreSQL schema",
            priority=TaskPriority.HIGH,
        )
        self.assertEqual(t1.project_id, self.project.project_id)
        task_ids = [t.task_id for t in self.project.tasks]
        self.assertIn(t1.task_id, task_ids)
        self.assertEqual(self.project.get_task(t1.task_id), t1)

    def test_project_add_task_instance(self):
        t1 = Task.create(
            project_id=self.project.project_id,
            title="External Task Instance",
        )
        self.project.add_task(t1)
        task_ids = [t.task_id for t in self.project.tasks]
        self.assertIn(t1.task_id, task_ids)

    def test_project_rejects_task_from_another_project(self):
        other_project = Project.create(name="other-proj", workspace=self.tmp_dir)
        foreign_task = Task.create(
            project_id=other_project.project_id,
            title="Foreign Task",
        )
        with self.assertRaises(ValueError):
            self.project.add_task(foreign_task)

    def test_project_rejects_cross_project_dependency(self):
        other_project = Project.create(name="other-proj", workspace=self.tmp_dir)
        t_a = self.project.add_task(title="Project A Task")
        t_foreign = other_project.add_task(title="Project B Task")

        with self.assertRaises(ValueError):
            self.project.add_task_dependency(t_a.task_id, t_foreign.task_id)

    def test_project_rejects_direct_cycle(self):
        t_a = self.project.add_task(title="Task A")
        t_b = self.project.add_task(title="Task B")

        self.project.add_task_dependency(t_b.task_id, t_a.task_id)  # B depends on A
        with self.assertRaises(ValueError):
            self.project.add_task_dependency(t_a.task_id, t_b.task_id)  # A depends on B -> Cycle!

    def test_project_rejects_indirect_cycle(self):
        t_a = self.project.add_task(title="Task A")
        t_b = self.project.add_task(title="Task B")
        t_c = self.project.add_task(title="Task C")

        self.project.add_task_dependency(t_b.task_id, t_a.task_id)  # B -> A
        self.project.add_task_dependency(t_c.task_id, t_b.task_id)  # C -> B

        # C depends on B which depends on A.
        # Adding A -> C creates cycle A -> C -> B -> A
        with self.assertRaises(ValueError):
            self.project.add_task_dependency(t_a.task_id, t_c.task_id)

    # --- Component Ownership ---

    def test_valid_component_ownership(self):
        comp = self.project.add_component(
            "backend",
            ComponentType.BACKEND,
            "src/backend",
        )
        t = self.project.add_task(
            title="Backend Task",
            component_id=comp.component_id,
        )
        self.assertEqual(t.component_id, comp.component_id)

    def test_nonexistent_component_ownership_rejected(self):
        with self.assertRaises(ValueError):
            self.project.add_task(
                title="Invalid Component Task",
                component_id="comp_nonexistent",
            )

    def test_foreign_component_ownership_rejected(self):
        other_proj = Project.create(name="other-proj", workspace=self.tmp_dir)
        foreign_comp = other_proj.add_component(
            "frontend",
            ComponentType.FRONTEND,
            "src/frontend",
        )
        with self.assertRaises(ValueError):
            self.project.add_task(
                title="Cross Component Task",
                component_id=foreign_comp.component_id,
            )

    # --- Serialization ---

    def test_task_serialization_roundtrip(self):
        comp = self.project.add_component(
            "backend",
            ComponentType.BACKEND,
            "backend",
        )
        t = self.project.add_task(
            title="Integration Task",
            description="Integrate module X",
            priority=TaskPriority.CRITICAL,
            component_id=comp.component_id,
            metadata={"env": "staging", "retry_count": 0},
        )
        t.set_status(TaskStatus.READY)

        data = t.to_dict()
        self.assertIsInstance(data, dict)
        self.assertEqual(data["task_id"], t.task_id)
        self.assertEqual(data["project_id"], self.project.project_id)
        self.assertEqual(data["title"], "Integration Task")
        self.assertEqual(data["description"], "Integrate module X")
        self.assertEqual(data["status"], "READY")
        self.assertEqual(data["priority"], "CRITICAL")
        self.assertEqual(data["component_id"], comp.component_id)
        self.assertEqual(data["metadata"], {"env": "staging", "retry_count": 0})

        restored_task = Task.from_dict(data)
        self.assertEqual(restored_task.task_id, t.task_id)
        self.assertEqual(restored_task.project_id, t.project_id)
        self.assertEqual(restored_task.title, t.title)
        self.assertEqual(restored_task.description, t.description)
        self.assertEqual(restored_task.status, t.status)
        self.assertEqual(restored_task.priority, t.priority)
        self.assertEqual(restored_task.dependencies, t.dependencies)
        self.assertEqual(restored_task.component_id, t.component_id)
        self.assertEqual(restored_task.metadata, t.metadata)
        self.assertEqual(restored_task.created_at, t.created_at)
        self.assertEqual(restored_task.updated_at, t.updated_at)

    def test_project_serialization_includes_tasks(self):
        t1 = self.project.add_task(title="Task 1")
        t2 = self.project.add_task(title="Task 2")
        self.project.add_task_dependency(t2.task_id, t1.task_id)

        proj_dict = self.project.to_dict()
        self.assertIn("tasks", proj_dict)
        serialized_task_ids = [td["task_id"] for td in proj_dict["tasks"]]
        self.assertIn(t1.task_id, serialized_task_ids)
        self.assertIn(t2.task_id, serialized_task_ids)

        restored_proj = Project.from_dict(proj_dict)
        restored_task_ids = [t.task_id for t in restored_proj.tasks]
        self.assertIn(t1.task_id, restored_task_ids)
        self.assertIn(t2.task_id, restored_task_ids)
        self.assertIn(t1.task_id, restored_proj.get_task(t2.task_id).dependencies)


if __name__ == "__main__":
    unittest.main()
