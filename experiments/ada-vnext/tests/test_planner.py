"""
ADA vNext — Planning Engine Unit Tests
"""

import unittest
from ada_vnext.core.models import Project, PlanStatus
from ada_vnext.planner.engine import Planner

class TestVNextPlanner(unittest.TestCase):
    def test_create_plan_dag_decomposition(self):
        planner = Planner()
        proj = Project("API Project", workspace=".")
        plan = planner.create_plan(proj, "Construir API REST")

        self.assertEqual(plan.project_id, proj.project_id)
        self.assertGreater(len(plan.task_ids), 0)
        self.assertEqual(plan.status, PlanStatus.READY)

        # Check task dependencies
        t_arch = [t for t in proj.tasks if "arquitectura" in t.title][0]
        t_backend = [t for t in proj.tasks if "backend" in t.title][0]
        self.assertIn(t_arch.task_id, t_backend.dependencies)

    def test_invalid_objective_rejected(self):
        planner = Planner()
        proj = Project("API Project", workspace=".")
        with self.assertRaises(ValueError):
            planner.create_plan(proj, "")

if __name__ == "__main__":
    unittest.main()
