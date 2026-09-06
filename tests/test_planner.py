"""Tests for ADA Planner Model (Phase 11.3)."""

import unittest
import tempfile
import shutil
from datetime import datetime, timezone

from ada.project import Project, ProjectComponent, ComponentType
from ada.task import Task, TaskPriority, TaskStatus
from ada.planner import Planner, Plan, PlanStatus, PlanStep


class TestPlannerModel(unittest.TestCase):
    """Test suite for Planner, Plan, PlanStatus, and DAG topological sort."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.project = Project.create(
            name="inventory-system",
            workspace=self.tmp_dir,
            description="Inventory management system",
        )
        self.planner = Planner()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- Plan & PlanStatus Core ---

    def test_plan_creation_valid(self):
        plan = self.planner.create_plan(
            project=self.project,
            objective="Crear una aplicación web de inventario",
        )
        self.assertIsNotNone(plan)
        self.assertTrue(plan.plan_id.startswith("plan_"))
        self.assertEqual(plan.project_id, self.project.project_id)
        self.assertEqual(plan.objective, "Crear una aplicación web de inventario")
        self.assertEqual(plan.status, PlanStatus.READY)
        self.assertGreater(len(plan.task_ids), 0)
        self.assertIsNotNone(plan.created_at)

    def test_empty_objective_rejected(self):
        with self.assertRaises(ValueError):
            self.planner.create_plan(project=self.project, objective="")

        with self.assertRaises(ValueError):
            self.planner.create_plan(project=self.project, objective="   ")

    def test_none_project_rejected(self):
        with self.assertRaises(ValueError):
            self.planner.create_plan(project=None, objective="Valid objective")

    def test_plan_id_uniqueness(self):
        plan1 = self.planner.create_plan(project=self.project, objective="Objective 1")
        plan2 = self.planner.create_plan(project=self.project, objective="Objective 2")
        self.assertNotEqual(plan1.plan_id, plan2.plan_id)

    # --- Project & Task Integration ---

    def test_planner_creates_tasks_in_project(self):
        initial_task_count = len(self.project.tasks)
        plan = self.planner.create_plan(
            project=self.project,
            objective="Sistema de gestión de inventario",
        )
        self.assertGreater(len(self.project.tasks), initial_task_count)
        
        project_task_ids = [t.task_id for t in self.project.tasks]
        for tid in plan.task_ids:
            self.assertIn(tid, project_task_ids)

    def test_task_priorities_assigned_correctly(self):
        plan = self.planner.create_plan(
            project=self.project,
            objective="Sistema web completo",
        )
        for tid in plan.task_ids:
            task = self.project.get_task(tid)
            self.assertIsNotNone(task)
            self.assertIsInstance(task.priority, TaskPriority)

    # --- Component Association ---

    def test_component_mapping_when_components_exist(self):
        comp_fe = self.project.add_component("frontend", ComponentType.FRONTEND, "src/fe")
        comp_be = self.project.add_component("backend", ComponentType.BACKEND, "src/be")
        comp_db = self.project.add_component("database", ComponentType.DATABASE, "src/db")

        plan = self.planner.create_plan(
            project=self.project,
            objective="Plataforma web con frontend y backend",
        )

        mapped_components = set()
        for tid in plan.task_ids:
            task = self.project.get_task(tid)
            if task.component_id:
                mapped_components.add(task.component_id)

        self.assertIn(comp_be.component_id, mapped_components)
        self.assertIn(comp_fe.component_id, mapped_components)

    def test_component_mapping_handles_no_components(self):
        # Empty components in project
        plan = self.planner.create_plan(
            project=self.project,
            objective="Sistema simple sin componentes previos",
        )
        self.assertGreater(len(plan.task_ids), 0)
        # All created tasks have valid None or existing component_ids
        for tid in plan.task_ids:
            task = self.project.get_task(tid)
            if task.component_id:
                self.assertIsNotNone(self.project.get_component(task.component_id))

    # --- Topological Sort & Execution Order ---

    def test_topological_sort_linear_dag(self):
        # Create a simple A -> B -> C linear DAG
        t_a = self.project.add_task(title="Task A")
        t_b = self.project.add_task(title="Task B")
        t_c = self.project.add_task(title="Task C")

        self.project.add_task_dependency(t_b.task_id, t_a.task_id)  # B depends on A
        self.project.add_task_dependency(t_c.task_id, t_b.task_id)  # C depends on B

        plan = Plan.create(
            project_id=self.project.project_id,
            objective="Linear DAG Test",
            task_ids=[t_a.task_id, t_b.task_id, t_c.task_id],
        )

        order = plan.get_execution_order(self.project)
        self.assertEqual(order, [t_a.task_id, t_b.task_id, t_c.task_id])

    def test_topological_sort_diamond_dag(self):
        # Create a diamond DAG: A -> B, A -> C, B & C -> D
        t_a = self.project.add_task(title="Task A")
        t_b = self.project.add_task(title="Task B")
        t_c = self.project.add_task(title="Task C")
        t_d = self.project.add_task(title="Task D")

        self.project.add_task_dependency(t_b.task_id, t_a.task_id)
        self.project.add_task_dependency(t_c.task_id, t_a.task_id)
        self.project.add_task_dependency(t_d.task_id, t_b.task_id)
        self.project.add_task_dependency(t_d.task_id, t_c.task_id)

        plan = Plan.create(
            project_id=self.project.project_id,
            objective="Diamond DAG Test",
            task_ids=[t_a.task_id, t_b.task_id, t_c.task_id, t_d.task_id],
        )

        order = plan.get_execution_order(self.project)
        self.assertEqual(order[0], t_a.task_id)
        self.assertEqual(order[-1], t_d.task_id)
        self.assertIn(order[1], [t_b.task_id, t_c.task_id])
        self.assertIn(order[2], [t_b.task_id, t_c.task_id])

    def test_topological_sort_rejects_cycle(self):
        t_a = self.project.add_task(title="Task A")
        t_b = self.project.add_task(title="Task B")
        t_c = self.project.add_task(title="Task C")

        t_b.add_dependency(t_a.task_id, _touch=False)
        t_c.add_dependency(t_b.task_id, _touch=False)
        # Bypass project validation to simulate a corrupted/cyclic task graph
        t_a._dependencies.add(t_c.task_id)

        plan = Plan(
            plan_id="plan_cycle_test",
            project_id=self.project.project_id,
            objective="Cycle Test",
            task_ids=[t_a.task_id, t_b.task_id, t_c.task_id],
        )

        with self.assertRaises(ValueError):
            plan.get_execution_order(self.project)

    # --- Plan Status & Transitions ---

    def test_plan_status_transitions(self):
        plan = self.planner.create_plan(
            project=self.project,
            objective="Status test",
        )
        self.assertEqual(plan.status, PlanStatus.READY)

        plan.set_status(PlanStatus.COMPLETED)
        self.assertEqual(plan.status, PlanStatus.COMPLETED)

        plan.set_status("CANCELLED")
        self.assertEqual(plan.status, PlanStatus.CANCELLED)

        with self.assertRaises(ValueError):
            plan.set_status("INVALID_STATUS")

    # --- Plan Serialization & Deserialization ---

    def test_plan_serialization_roundtrip(self):
        plan = self.planner.create_plan(
            project=self.project,
            objective="Serialization objective test",
        )

        data = plan.to_dict()
        self.assertIsInstance(data, dict)
        self.assertEqual(data["plan_id"], plan.plan_id)
        self.assertEqual(data["project_id"], plan.project_id)
        self.assertEqual(data["objective"], plan.objective)
        self.assertEqual(data["task_ids"], list(plan.task_ids))
        self.assertEqual(data["status"], "READY")

        restored_plan = Plan.from_dict(data)
        self.assertEqual(restored_plan.plan_id, plan.plan_id)
        self.assertEqual(restored_plan.project_id, plan.project_id)
        self.assertEqual(restored_plan.objective, plan.objective)
        self.assertEqual(restored_plan.task_ids, plan.task_ids)
        self.assertEqual(restored_plan.status, plan.status)
        self.assertEqual(restored_plan.created_at, plan.created_at)
        self.assertEqual(restored_plan.updated_at, plan.updated_at)

    # --- Replanning ---

    def test_replan_creates_independent_plan(self):
        plan1 = self.planner.create_plan(
            project=self.project,
            objective="Versión 1 del proyecto",
        )

        plan2 = self.planner.replan(
            project=self.project,
            objective="Versión 2 ampliada del proyecto",
        )

        self.assertNotEqual(plan1.plan_id, plan2.plan_id)
        self.assertEqual(plan1.objective, "Versión 1 del proyecto")
        self.assertEqual(plan2.objective, "Versión 2 ampliada del proyecto")
        self.assertEqual(plan1.project_id, self.project.project_id)
        self.assertEqual(plan2.project_id, self.project.project_id)

    # --- Structured Plan Steps ---

    def test_get_steps_returns_ordered_plan_steps(self):
        plan = self.planner.create_plan(
            project=self.project,
            objective="Sistema de inventario",
        )

        steps = plan.get_steps(self.project)
        self.assertEqual(len(steps), len(plan.task_ids))
        for idx, step in enumerate(steps, 1):
            self.assertIsInstance(step, PlanStep)
            self.assertEqual(step.step_index, idx)
            self.assertTrue(step.title)
            self.assertTrue(step.task_id)


if __name__ == "__main__":
    unittest.main()
