import os
import sys
import unittest
import tempfile
import shutil
from pathlib import Path

from ada.project import Project, ProjectComponent, ProjectStatus, ComponentType


class TestProjectModel(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()

    def tearDown(self):
        if os.path.exists(self.tmp_dir):
            shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # 1. Identity Tests
    def test_project_identity_generation_and_uniqueness(self):
        proj1 = Project.create(name="project-alpha", workspace=self.workspace)
        proj2 = Project.create(name="project-beta", workspace=self.workspace)

        self.assertTrue(proj1.project_id.startswith("proj_"))
        self.assertTrue(proj2.project_id.startswith("proj_"))
        self.assertNotEqual(proj1.project_id, proj2.project_id)

    def test_project_identity_stability(self):
        proj = Project.create(name="stable-proj", workspace=self.workspace, project_id="custom_123")
        self.assertEqual(proj.project_id, "custom_123")

    def test_project_id_non_empty_validation(self):
        with self.assertRaises(ValueError):
            Project(project_id="", name="test", workspace=self.workspace)

        with self.assertRaises(ValueError):
            Project.create(name="", workspace=self.workspace)

    # 2. Status Tests
    def test_valid_statuses_and_parsing(self):
        proj = Project.create(name="status-test", workspace=self.workspace)
        self.assertEqual(proj.status, ProjectStatus.PLANNING)

        for status_val in ["READY", "RUNNING", "PAUSED", "BLOCKED", "COMPLETED", "FAILED", "CANCELLED"]:
            proj.set_status(status_val)
            self.assertEqual(proj.status, ProjectStatus[status_val])

    def test_invalid_status_rejection(self):
        proj = Project.create(name="status-test", workspace=self.workspace)
        with self.assertRaises(ValueError):
            proj.set_status("INVALID_STATUS_XYZ")

        with self.assertRaises(TypeError):
            proj.set_status(12345)

    # 3. Component Tests
    def test_add_multiple_components(self):
        proj = Project.create(name="multi-component", workspace=self.workspace)

        fe = proj.add_component("frontend", ComponentType.FRONTEND, self.workspace / "frontend")
        be = proj.add_component("backend", ComponentType.BACKEND, self.workspace / "backend")
        db = proj.add_component("database", ComponentType.DATABASE, self.workspace / "db")
        infra = proj.add_component("infra", ComponentType.INFRASTRUCTURE, self.workspace / "infra")

        self.assertEqual(len(proj.components), 4)
        self.assertEqual(fe.component_type, ComponentType.FRONTEND)
        self.assertEqual(be.component_type, ComponentType.BACKEND)
        self.assertEqual(db.component_type, ComponentType.DATABASE)
        self.assertEqual(infra.component_type, ComponentType.INFRASTRUCTURE)

    def test_duplicate_component_id_or_name_rejected(self):
        proj = Project.create(name="dup-test", workspace=self.workspace)
        proj.add_component("frontend", ComponentType.FRONTEND, self.workspace / "frontend", component_id="fe_1")

        # Duplicate ID
        with self.assertRaises(ValueError):
            proj.add_component("frontend2", ComponentType.FRONTEND, self.workspace / "fe2", component_id="fe_1")

        # Duplicate Name (case-insensitive)
        with self.assertRaises(ValueError):
            proj.add_component("FRONTEND", ComponentType.FRONTEND, self.workspace / "fe2")

    def test_get_and_remove_component(self):
        proj = Project.create(name="lookup-test", workspace=self.workspace)
        comp = proj.add_component("backend", ComponentType.BACKEND, self.workspace / "backend", component_id="be_100")

        self.assertEqual(proj.get_component("be_100"), comp)
        self.assertEqual(proj.get_component("backend"), comp)
        self.assertEqual(proj.get_component("BACKEND"), comp)
        self.assertIsNone(proj.get_component("non_existent"))

        removed = proj.remove_component("backend")
        self.assertEqual(removed, comp)
        self.assertIsNone(proj.get_component("backend"))
        self.assertEqual(len(proj.components), 0)

    # 4. Workspace & Security Tests
    def test_workspace_component_containment(self):
        proj = Project.create(name="security-test", workspace=self.workspace)

        # Valid in-workspace paths
        proj.add_component("web", ComponentType.FRONTEND, "web_app")
        proj.add_component("api", ComponentType.BACKEND, self.workspace / "api_app")

        # Invalid outside path
        outside_path = Path(tempfile.gettempdir()) / "outside_dir"
        with self.assertRaises(ValueError):
            proj.add_component("outside", ComponentType.OTHER, outside_path)

    def test_parent_traversal_component_path_rejected(self):
        proj = Project.create(name="traversal-test", workspace=self.workspace)
        with self.assertRaises(ValueError):
            proj.add_component("evil", ComponentType.OTHER, self.workspace / ".." / "other")

    # 5. Serialization Tests
    def test_to_dict_and_from_dict_roundtrip(self):
        proj = Project.create(
            name="serial-test",
            workspace=self.workspace,
            description="Test project for serialization",
            metadata={"env": "staging", "version": 1}
        )
        proj.add_component("ui", ComponentType.FRONTEND, self.workspace / "ui", description="UI frontend")
        proj.add_component("srv", ComponentType.BACKEND, self.workspace / "srv", description="API server")
        proj.set_status(ProjectStatus.READY)

        data = proj.to_dict()
        self.assertIsInstance(data, dict)
        self.assertEqual(data["name"], "serial-test")
        self.assertEqual(data["status"], "READY")
        self.assertEqual(len(data["components"]), 2)

        # Reconstruct via from_dict
        restored = Project.from_dict(data)
        self.assertEqual(restored.project_id, proj.project_id)
        self.assertEqual(restored.name, proj.name)
        self.assertEqual(restored.workspace, proj.workspace)
        self.assertEqual(restored.status, ProjectStatus.READY)
        self.assertEqual(len(restored.components), 2)
        self.assertEqual(restored.to_dict(), data)

    # 6. Immutability Tests
    def test_immutable_identity_fields(self):
        proj = Project.create(name="immutable-test", workspace=self.workspace)

        with self.assertRaises(AttributeError):
            proj.project_id = "hacked_id"

        with self.assertRaises(AttributeError):
            proj.workspace = Path("/tmp/hacked")

        with self.assertRaises(AttributeError):
            proj.created_at = "2000-01-01T00:00:00Z"


if __name__ == "__main__":
    unittest.main()
