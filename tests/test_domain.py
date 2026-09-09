"""
Unit tests for ADA 0.4 Canonical Domain Models (Task, TaskTree, SessionState).
"""

import unittest
from ada.domain.task import Task, TaskPriority, TaskStatus
from ada.domain.task_tree import TaskTree
from ada.domain.session import SessionState


class TestCanonicalDomainModels(unittest.TestCase):
    """Test suite verifying Task, TaskTree, and SessionState domain invariants."""

    # --- Task Domain Tests ---

    def test_task_creation_and_properties(self):
        task = Task.create(
            project_id="proj_1",
            title="Domain Task Title",
            description="Domain description",
            priority=TaskPriority.HIGH,
        )
        self.assertTrue(task.id.startswith("task_"))
        self.assertEqual(task.id, task.task_id)
        self.assertEqual(task.project_id, "proj_1")
        self.assertEqual(task.title, "Domain Task Title")
        self.assertEqual(task.objective, "Domain Task Title")
        self.assertEqual(task.status, TaskStatus.PENDING)
        self.assertEqual(task.priority, TaskPriority.HIGH)
        self.assertEqual(task.dependencies, ())

    def test_task_validation(self):
        with self.assertRaises(ValueError):
            Task.create(project_id="proj_1", title="")

        with self.assertRaises(ValueError):
            Task.create(project_id="", title="Valid")

    def test_task_status_transitions(self):
        task = Task.create(project_id="proj_1", title="Transition Task")

        task.set_status(TaskStatus.READY)
        self.assertEqual(task.status, TaskStatus.READY)

        task.set_status(TaskStatus.RUNNING)
        self.assertEqual(task.status, TaskStatus.RUNNING)

        task.set_status(TaskStatus.COMPLETED)
        self.assertEqual(task.status, TaskStatus.COMPLETED)

        # COMPLETED -> RUNNING is invalid
        with self.assertRaises(ValueError):
            task.set_status(TaskStatus.RUNNING)

    def test_task_serialization_roundtrip(self):
        task = Task.create(
            project_id="proj_1",
            title="Serializable Task",
            description="Testing serialization",
            priority=TaskPriority.CRITICAL,
            metadata={"key": "value"},
        )
        task.set_status(TaskStatus.READY)

        data = task.to_dict()
        restored = Task.from_dict(data)

        self.assertEqual(restored.id, task.id)
        self.assertEqual(restored.project_id, task.project_id)
        self.assertEqual(restored.title, task.title)
        self.assertEqual(restored.status, TaskStatus.READY)
        self.assertEqual(restored.priority, TaskPriority.CRITICAL)
        self.assertEqual(restored.metadata, {"key": "value"})

    # --- TaskTree Domain Tests ---

    def test_task_tree_construction_and_ready_tasks(self):
        tree = TaskTree()
        t1 = Task.create(project_id="p1", title="Step 1", task_id="t1")
        t2 = Task.create(project_id="p1", title="Step 2", task_id="t2", dependencies=["t1"])
        t3 = Task.create(project_id="p1", title="Step 3", task_id="t3", dependencies=["t2"])

        tree.add_task(t1)
        tree.add_task(t2)
        tree.add_task(t3)

        self.assertEqual(tree.root_task_id, "t1")
        self.assertEqual(len(tree.tasks), 3)

        # Initially, only t1 is ready (dependencies completed)
        ready = tree.get_ready_tasks()
        self.assertEqual([t.id for t in ready], ["t1"])

        # Mark t1 completed
        tree.mark_completed("t1", result="t1 done")
        ready = tree.get_ready_tasks()
        self.assertEqual([t.id for t in ready], ["t2"])

        # Mark t2 completed
        tree.mark_completed("t2", result="t2 done")
        ready = tree.get_ready_tasks()
        self.assertEqual([t.id for t in ready], ["t3"])

    def test_task_tree_cycle_detection(self):
        tree = TaskTree()
        t1 = Task.create(project_id="p1", title="Step 1", task_id="t1", dependencies=["t2"])
        t2 = Task.create(project_id="p1", title="Step 2", task_id="t2")

        tree.add_task(t2)
        # Adding t1 where t1 depends on t2 and t2 depends on t1 would create cycle
        t2.add_dependency("t1")
        with self.assertRaises(ValueError):
            tree.add_task(t1)

    def test_task_tree_failure_blocks_downstream(self):
        tree = TaskTree()
        t1 = Task.create(project_id="p1", title="Step 1", task_id="t1")
        t2 = Task.create(project_id="p1", title="Step 2", task_id="t2", dependencies=["t1"])

        tree.add_task(t1)
        tree.add_task(t2)

        tree.mark_failed("t1", error="Syntax error")
        self.assertEqual(tree.get_task("t1").status, TaskStatus.FAILED)
        self.assertEqual(tree.get_task("t2").status, TaskStatus.BLOCKED)

    # --- SessionState Domain Tests ---

    def test_session_state_creation_and_messaging(self):
        state = SessionState(session_id="sess_123", workspace_path="/workspace")
        self.assertEqual(state.session_id, "sess_123")
        self.assertEqual(state.workspace_path, "/workspace")
        self.assertEqual(state.active_mode, "CODE")
        self.assertEqual(len(state.messages), 0)

        state.add_message("user", "Hello ADA")
        self.assertEqual(len(state.messages), 1)
        self.assertEqual(state.messages[0]["content"], "Hello ADA")

    def test_session_state_serialization(self):
        tree = TaskTree()
        t1 = Task.create(project_id="p1", title="Step 1", task_id="t1")
        tree.add_task(t1)

        state = SessionState(session_id="sess_456", workspace_path="/w", task_tree=tree)
        state.add_message("system", "System prompt")

        data = state.to_dict()
        restored = SessionState.from_dict(data)

        self.assertEqual(restored.session_id, "sess_456")
        self.assertEqual(restored.workspace_path, "/w")
        self.assertIsNotNone(restored.task_tree)
        self.assertEqual(restored.task_tree.get_task("t1").title, "Step 1")


if __name__ == "__main__":
    unittest.main()
