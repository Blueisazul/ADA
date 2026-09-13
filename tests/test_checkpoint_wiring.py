"""
Tests for ADA 0.4 Phase 8.5-B: CheckpointManager Production Wiring.

Validates that:
1. Production factories instantiate a CheckpointManager.
2. ToolDispatcher receives that exact instance.
3. PlanDrivenOrchestrator receives that exact instance.
4. Exactly one CheckpointManager instance exists per composition (no duplicate instances).
5. Mutating operations via the production composition utilize the existing checkpoint manager.
6. A rollback in production strictly preserves files previously modified or untracked by the user.
7. Backward compatibility: passing checkpoint_manager=None is respected.
"""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from ada.application import (
    build_application,
    build_orchestrated_application,
)
from ada.checkpoint.manager import CheckpointManager
from ada.core.controller import HostController
from ada.orchestrator import PlanDrivenOrchestrator
from ada.tools.dispatcher import ToolDispatcher


class TestCheckpointProductionWiring(unittest.TestCase):
    """Verifies wiring and lifecycle of CheckpointManager in production factories."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="test_cp_wiring_")
        self.workspace = Path(self.temp_dir.name).resolve()

        # Initialize a real Git repository in workspace to test GitWorkspaceBackend in production
        subprocess.run(["git", "init"], cwd=self.workspace, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "TestUser"], cwd=self.workspace, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.workspace, check=True, capture_output=True)

        # Create an initial commit
        readme = self.workspace / "README.md"
        readme.write_text("# Test Repo\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=self.workspace, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "initial commit"], cwd=self.workspace, check=True, capture_output=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_01_factory_creates_checkpoint_manager(self) -> None:
        """1. Production factory build_orchestrated_application creates a CheckpointManager."""
        orchestrator, loop, ws = build_orchestrated_application(workspace_override=self.workspace)

        self.assertIsInstance(orchestrator.checkpoint_manager, CheckpointManager)
        self.assertIsInstance(loop.dispatcher.checkpoint_manager, CheckpointManager)

    def test_02_dispatcher_receives_same_instance(self) -> None:
        """2. ToolDispatcher receives the CheckpointManager instance."""
        orchestrator, loop, ws = build_orchestrated_application(workspace_override=self.workspace)

        self.assertIsNotNone(loop.dispatcher.checkpoint_manager)
        self.assertIs(loop.dispatcher.checkpoint_manager, orchestrator.checkpoint_manager)

    def test_03_orchestrator_receives_same_instance(self) -> None:
        """3. PlanDrivenOrchestrator receives that same instance."""
        orchestrator, loop, ws = build_orchestrated_application(workspace_override=self.workspace)

        self.assertIsNotNone(orchestrator.checkpoint_manager)
        self.assertIs(orchestrator.checkpoint_manager, loop.dispatcher.checkpoint_manager)

    def test_04_single_instance_per_composition(self) -> None:
        """4. No duplicate CheckpointManager instances are created within the same composition."""
        controller = HostController(workspace_path=self.workspace)

        self.assertIsInstance(controller.checkpoint_manager, CheckpointManager)
        self.assertIs(controller.checkpoint_manager, controller.orchestrator.checkpoint_manager)
        self.assertIs(controller.checkpoint_manager, controller.loop.dispatcher.checkpoint_manager)

    def test_05_mutating_operation_utilizes_checkpoint_manager(self) -> None:
        """5. Mutating tool operations in production composition utilize the checkpoint manager."""
        orchestrator, loop, ws = build_orchestrated_application(
            workspace_override=self.workspace,
            approval_callback=lambda _: True,
        )
        cp_mgr: CheckpointManager = orchestrator.checkpoint_manager
        self.assertIsNotNone(cp_mgr)

        target_file = self.workspace / "sample.txt"
        target_file.write_text("line 1\n", encoding="utf-8")

        # Create active checkpoint
        cp_res = cp_mgr.create_checkpoint(session_id="sess_prod_1", step_id="step_1")
        self.assertTrue(cp_res.success)
        self.assertEqual(cp_mgr.active_checkpoint_id, cp_res.checkpoint_id)

        # Dispatch mutating tool (apply_patch)
        patch_result = loop.dispatcher.dispatch(
            "apply_patch",
            {
                "path": "sample.txt",
                "content": "line 1\nline 2\n",
                "expected_old": "line 1\n",
            },
        )
        self.assertIn("Patched", patch_result)

        # Verify mutation was recorded in manifest
        manifest = cp_mgr.checkpoints[cp_res.checkpoint_id]
        self.assertIn("sample.txt", manifest.records)
        self.assertEqual(manifest.records["sample.txt"].operation.value.lower(), "modified")

    def test_06_rollback_preserves_preexisting_user_modifications(self) -> None:
        """6. Production rollback preserves user uncommitted modifications and untracked files."""
        # A. Pre-existing user-modified file (tracked in Git, modified in working tree by user)
        user_file = self.workspace / "user_config.txt"
        user_file.write_text("user_v1\n", encoding="utf-8")
        subprocess.run(["git", "add", "user_config.txt"], cwd=self.workspace, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "add user_config"], cwd=self.workspace, check=True, capture_output=True)

        # User modifies user_config.txt WITHOUT committing
        user_file.write_text("user_v1_UNCOMMITTED_CHANGES\n", encoding="utf-8")

        # B. Pre-existing user untracked file
        untracked_file = self.workspace / "notes.txt"
        untracked_file.write_text("user uncommitted notes\n", encoding="utf-8")

        # C. File that ADA will modify
        ada_file = self.workspace / "ada_module.py"
        ada_file.write_text("def run(): pass\n", encoding="utf-8")
        subprocess.run(["git", "add", "ada_module.py"], cwd=self.workspace, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "add ada_module"], cwd=self.workspace, check=True, capture_output=True)

        # D. Build production composition with auto-approval
        orchestrator, loop, ws = build_orchestrated_application(
            workspace_override=self.workspace,
            approval_callback=lambda _: True,
        )
        cp_mgr: CheckpointManager = orchestrator.checkpoint_manager

        # E. Create checkpoint for step
        cp_res = cp_mgr.create_checkpoint(session_id="sess_prod_2", step_id="step_modify")
        self.assertTrue(cp_res.success)
        checkpoint_id = cp_res.checkpoint_id

        # F. Dispatch mutation on ada_module.py and create an ADA new file
        loop.dispatcher.dispatch(
            "apply_patch",
            {
                "path": "ada_module.py",
                "content": "def run(): return 'broken'\n",
                "expected_old": "def run(): pass\n",
            },
        )
        ada_new_file = self.workspace / "ada_scratch.py"
        loop.dispatcher.dispatch(
            "apply_patch",
            {
                "path": "ada_scratch.py",
                "content": "# newly created by ada\n",
            },
        )
        self.assertTrue(ada_new_file.exists())

        # G. Rollback step
        rollback_res = cp_mgr.rollback(checkpoint_id)
        self.assertTrue(rollback_res.success)

        # H. Verify ADA modifications are reverted
        self.assertEqual(ada_file.read_text(encoding="utf-8"), "def run(): pass\n")
        self.assertFalse(ada_new_file.exists())

        # I. CRITICAL GUARANTEE: Verify user files are strictly PRESERVED
        self.assertEqual(user_file.read_text(encoding="utf-8"), "user_v1_UNCOMMITTED_CHANGES\n")
        self.assertTrue(untracked_file.exists())
        self.assertEqual(untracked_file.read_text(encoding="utf-8"), "user uncommitted notes\n")

    def test_07_explicit_none_compatibility(self) -> None:
        """7. Compatibility: Passing checkpoint_manager=None explicitly is preserved."""
        orchestrator, loop, ws = build_orchestrated_application(
            workspace_override=self.workspace,
            checkpoint_manager=None,
        )
        self.assertIsNone(orchestrator.checkpoint_manager)
        self.assertIsNone(loop.dispatcher.checkpoint_manager)

        controller = HostController(
            workspace_path=self.workspace,
            checkpoint_manager=None,
        )
        self.assertIsNone(controller.checkpoint_manager)
        self.assertIsNone(controller.orchestrator.checkpoint_manager)
        self.assertIsNone(controller.loop.dispatcher.checkpoint_manager)

    def test_08_build_application_backward_compatibility(self) -> None:
        """8. build_application() backwards compatibility wires CheckpointManager to loop dispatcher."""
        loop, ws = build_application(workspace_override=self.workspace)
        self.assertIsInstance(loop.dispatcher.checkpoint_manager, CheckpointManager)
