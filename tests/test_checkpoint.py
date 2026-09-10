import os
from pathlib import Path
import shutil
import tempfile
import unittest

from ada.checkpoint.backend import AbstractCheckpointBackend
from ada.checkpoint.file_backend import FileSnapshotBackend
from ada.checkpoint.git_backend import GitWorkspaceBackend, is_secret_path
from ada.checkpoint.manager import CheckpointManager
from ada.checkpoint.models import (
    CheckpointManifest,
    CheckpointStatus,
    FileOperation,
    FileOwnership,
    RollbackResult,
)


class TestCheckpointAndRollback(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="test_ada_cp_")
        self.workspace = Path(self.tmp_dir).resolve()
        self.git_dir = self.workspace / ".git"
        self.git_dir.mkdir(parents=True, exist_ok=True)
        # Create dummy HEAD file for Git workspace simulation
        (self.git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_clean_tracked_file_rollback(self) -> None:
        file_a = self.workspace / "clean.txt"
        file_a.write_text("user_clean_content", encoding="utf-8")

        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        prep = mgr.prepare_mutation(path="clean.txt")
        self.assertTrue(prep.success)

        # ADA modifies file
        file_a.write_text("ada_modified_content", encoding="utf-8")
        mgr.record_post_mutation(path="clean.txt", operation=FileOperation.MODIFIED)

        # Rollback
        rb = mgr.rollback()
        self.assertTrue(rb.success)
        self.assertEqual(file_a.read_text(encoding="utf-8"), "user_clean_content")
        self.assertIn("clean.txt", rb.restored_files)

    def test_dirty_tracked_user_file_rollback(self) -> None:
        file_b = self.workspace / "dirty.txt"
        file_b.write_text("user_dirty_pre_ada", encoding="utf-8")

        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        prep = mgr.prepare_mutation(path="dirty.txt")
        self.assertTrue(prep.success)

        # ADA modifies file
        file_b.write_text("ada_overwrite", encoding="utf-8")
        mgr.record_post_mutation(path="dirty.txt", operation=FileOperation.MODIFIED)

        # Rollback restores user dirty pre-ADA state
        rb = mgr.rollback()
        self.assertTrue(rb.success)
        self.assertEqual(file_b.read_text(encoding="utf-8"), "user_dirty_pre_ada")

    def test_user_created_untracked_file_rollback(self) -> None:
        untracked = self.workspace / "untracked.py"
        untracked.write_text("print('user untracked')", encoding="utf-8")

        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        prep = mgr.prepare_mutation(path="untracked.py")
        self.assertTrue(prep.success)

        # ADA modifies untracked file
        untracked.write_text("print('ada modified untracked')", encoding="utf-8")
        mgr.record_post_mutation(path="untracked.py", operation=FileOperation.MODIFIED)

        # Rollback restores user untracked initial content
        rb = mgr.rollback()
        self.assertTrue(rb.success)
        self.assertEqual(untracked.read_text(encoding="utf-8"), "print('user untracked')")

    def test_ada_created_file_unlinked_on_rollback(self) -> None:
        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        prep = mgr.prepare_mutation(path="ada_new.py")
        self.assertTrue(prep.success)

        ada_file = self.workspace / "ada_new.py"
        ada_file.write_text("print('hello from ada')", encoding="utf-8")
        mgr.record_post_mutation(path="ada_new.py", operation=FileOperation.CREATED)

        self.assertTrue(ada_file.exists())

        # Rollback unlinks file created by ADA
        rb = mgr.rollback()
        self.assertTrue(rb.success)
        self.assertFalse(ada_file.exists())
        self.assertIn("ada_new.py", rb.removed_files)

    def test_ada_deleted_file_restored_on_rollback(self) -> None:
        target = self.workspace / "to_delete.txt"
        target.write_text("original content to be deleted", encoding="utf-8")

        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        prep = mgr.prepare_mutation(path="to_delete.txt")
        self.assertTrue(prep.success)

        # ADA deletes file
        target.unlink()
        mgr.record_post_mutation(path="to_delete.txt", operation=FileOperation.DELETED)

        self.assertFalse(target.exists())

        # Rollback recreates file
        rb = mgr.rollback()
        self.assertTrue(rb.success)
        self.assertTrue(target.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "original content to be deleted")

    def test_secret_file_mutation_blocked(self) -> None:
        secret_file = self.workspace / ".env"
        secret_file.write_text("API_KEY=supersecret", encoding="utf-8")

        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        # Attempt prepare_mutation on secret file
        prep = mgr.prepare_mutation(path=".env")
        self.assertFalse(prep.success)
        self.assertEqual(prep.error, "MUTATION_BLOCKED_SECRET_BACKUP_FORBIDDEN")

    def test_concurrent_modification_blocks_rollback(self) -> None:
        file_c = self.workspace / "conc.txt"
        file_c.write_text("pre_ada", encoding="utf-8")

        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        prep = mgr.prepare_mutation(path="conc.txt")
        self.assertTrue(prep.success)

        file_c.write_text("ada_post", encoding="utf-8")
        mgr.record_post_mutation(path="conc.txt", operation=FileOperation.MODIFIED)

        # External edit post-ADA
        file_c.write_text("user_external_edit_post_ada", encoding="utf-8")

        # Rollback must be blocked due to concurrent edit conflict
        rb = mgr.rollback()
        self.assertFalse(rb.success)
        self.assertEqual(rb.status, CheckpointStatus.ROLLBACK_BLOCKED)
        self.assertEqual(rb.reason, "CONCURRENT_MODIFICATION_CONFLICT")
        self.assertIn("conc.txt", rb.conflicts)
        # Content remains untouched
        self.assertEqual(file_c.read_text(encoding="utf-8"), "user_external_edit_post_ada")

    def test_mutation_failure_after_prepare_restores_safely(self) -> None:
        file_m = self.workspace / "partial.txt"
        file_m.write_text("original_before_partial", encoding="utf-8")

        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        prep = mgr.prepare_mutation(path="partial.txt")
        self.assertTrue(prep.success)

        # Partial tool write
        file_m.write_text("corrupted_partial_write", encoding="utf-8")
        # record_post_mutation NOT called because tool failed!

        manifest = mgr.get_active_checkpoint()
        self.assertTrue(manifest.records["partial.txt"].is_post_state_unknown)

        # Rollback restores pre-ADA snapshot safely
        rb = mgr.rollback()
        self.assertTrue(rb.success)
        self.assertEqual(file_m.read_text(encoding="utf-8"), "original_before_partial")

    def test_path_traversal_rejected(self) -> None:
        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        prep = mgr.prepare_mutation(path="../outside.txt")
        self.assertFalse(prep.success)
        self.assertIn("Path traversal", prep.error)

    def test_symlink_mutation_blocked(self) -> None:
        real_file = self.workspace / "real.txt"
        real_file.write_text("real", encoding="utf-8")

        symlink_file = self.workspace / "link.txt"
        try:
            os.symlink(real_file, symlink_file)
        except OSError:
            self.skipTest("Symlinks not supported on this Windows environment")

        mgr = CheckpointManager(self.workspace)
        cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp.success)

        prep = mgr.prepare_mutation(path="link.txt")
        self.assertFalse(prep.success)
        self.assertIn("Symlinks are not supported", prep.error)

    def test_non_git_backend_fallback(self) -> None:
        non_git_dir = Path(tempfile.mkdtemp(prefix="test_nongit_"))
        try:
            (non_git_dir / "file.txt").write_text("nongit_pre", encoding="utf-8")
            mgr = CheckpointManager(non_git_dir)
            self.assertIsInstance(mgr.backend, FileSnapshotBackend)

            cp = mgr.create_checkpoint(session_id="s1", step_id="step1")
            self.assertTrue(cp.success)

            mgr.prepare_mutation(path="file.txt")
            (non_git_dir / "file.txt").write_text("nongit_post", encoding="utf-8")
            mgr.record_post_mutation(path="file.txt", operation=FileOperation.MODIFIED)

            rb = mgr.rollback()
            self.assertTrue(rb.success)
            self.assertEqual((non_git_dir / "file.txt").read_text(encoding="utf-8"), "nongit_pre")
        finally:
            shutil.rmtree(non_git_dir, ignore_errors=True)

    def test_git_backend_detection(self) -> None:
        mgr = CheckpointManager(self.workspace)
        self.assertIsInstance(mgr.backend, GitWorkspaceBackend)

    def test_no_git_restore_or_reset_executed(self) -> None:
        # Inspect git_backend.py source code to confirm no git restore / git reset / git clean command calls
        from ada.checkpoint.git_backend import GitWorkspaceBackend
        import inspect

        source = inspect.getsource(GitWorkspaceBackend)
        self.assertNotIn('"restore"', source.lower())
        self.assertNotIn('"reset"', source.lower())
        self.assertNotIn('"clean"', source.lower())




if __name__ == "__main__":
    unittest.main()
