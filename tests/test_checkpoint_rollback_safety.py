import os
from pathlib import Path
import pytest
import tempfile
import uuid

from ada.checkpoint.manager import CheckpointManager
from ada.checkpoint.models import (
    CheckpointStatus,
    FileCheckpointRecord,
    FileOperation,
    FileOwnership,
    RollbackResult,
)


@pytest.fixture
def temp_workspace():
    with tempfile.TemporaryDirectory() as tmpdir:
        ws = Path(tmpdir).resolve()
        yield ws


def test_case_1_clean_checkpoint_rollback(temp_workspace: Path):
    """Caso 1: Checkpoint limpio -> rollback -> resultado esperado."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    # Pre-existing file
    f1 = temp_workspace / "existing.txt"
    f1.write_text("initial user content", encoding="utf-8")
    
    # Capture checkpoint
    cp_res = cm.create_checkpoint(session_id="s1", step_id="step1")
    assert cp_res.success
    ckpt_id = cp_res.checkpoint_id
    
    # Capture pre-mutation snapshot
    cm.prepare_mutation(ckpt_id, "existing.txt")
    
    # ADA modifies file
    f1.write_text("ada modified content", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "existing.txt")
    
    # Rollback
    rb_res = cm.rollback(ckpt_id)
    assert rb_res.success
    assert rb_res.status == CheckpointStatus.ROLLED_BACK
    assert f1.read_text(encoding="utf-8") == "initial user content"


def test_case_2_preexisting_tracked_user_changes_preserved(temp_workspace: Path):
    """Caso 2: Cambios preexistentes tracked -> rollback -> cambios conservados."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    # Pre-existing user file 1 (untouched by ADA)
    user_file = temp_workspace / "user_notes.txt"
    user_file.write_text("user private notes", encoding="utf-8")
    
    # ADA target file
    ada_file = temp_workspace / "code.py"
    ada_file.write_text("print('v1')", encoding="utf-8")
    
    cp_res = cm.create_checkpoint(session_id="s1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    
    cm.prepare_mutation(ckpt_id, "code.py")
    ada_file.write_text("print('v2')", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "code.py")
    
    # User modifies user_notes.txt in parallel
    user_file.write_text("user private notes updated", encoding="utf-8")
    
    rb_res = cm.rollback(ckpt_id)
    assert rb_res.success
    assert ada_file.read_text(encoding="utf-8") == "print('v1')"
    assert user_file.read_text(encoding="utf-8") == "user private notes updated"


def test_case_3_preexisting_untracked_user_changes_not_destroyed(temp_workspace: Path):
    """Caso 3: Cambios preexistentes untracked -> rollback -> no destruidos."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    cp_res = cm.create_checkpoint(session_id="s1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    
    # Untracked user file created before ADA execution
    untracked = temp_workspace / "untracked_user_config.env"
    untracked.write_text("API_KEY=secret123", encoding="utf-8")
    
    # ADA creates new file
    ada_created = temp_workspace / "generated.json"
    cm.prepare_mutation(ckpt_id, "generated.json")
    ada_created.write_text("{\"status\": \"ok\"}", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "generated.json")
    
    rb_res = cm.rollback(ckpt_id)
    assert rb_res.success
    assert not ada_created.exists()
    assert untracked.exists()
    assert untracked.read_text(encoding="utf-8") == "API_KEY=secret123"


def test_case_4_ada_modification_reverted(temp_workspace: Path):
    """Caso 4: Cambio ADA posterior al checkpoint -> rollback -> puede ser revertido."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    f1 = temp_workspace / "app.py"
    f1.write_text("def main(): pass", encoding="utf-8")
    
    cp_res = cm.create_checkpoint(session_id="s1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    
    cm.prepare_mutation(ckpt_id, "app.py")
    f1.write_text("def main(): raise Exception()", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "app.py")
    
    rb_res = cm.rollback(ckpt_id)
    assert rb_res.success
    assert f1.read_text(encoding="utf-8") == "def main(): pass"


def test_case_5_preexisting_user_changes_and_ada_changes_separated(temp_workspace: Path):
    """Caso 5: Cambios preexistentes + cambios ADA -> rollback -> separación correcta."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    user_file = temp_workspace / "README.md"
    user_file.write_text("# User Project", encoding="utf-8")
    
    ada_file = temp_workspace / "test_script.py"
    ada_file.write_text("# initial test", encoding="utf-8")
    
    cp_res = cm.create_checkpoint(session_id="s1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    
    cm.prepare_mutation(ckpt_id, "test_script.py")
    ada_file.write_text("# modified by ada", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "test_script.py")
    
    rb_res = cm.rollback(ckpt_id)
    assert rb_res.success
    assert user_file.read_text(encoding="utf-8") == "# User Project"
    assert ada_file.read_text(encoding="utf-8") == "# initial test"


def test_case_6_collision_blocks_rollback(temp_workspace: Path):
    """Caso 6: Colisión entre restauración del checkpoint y cambio post-ADA -> CONCURRENT_MODIFICATION_CONFLICT."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    target = temp_workspace / "shared.py"
    target.write_text("v1_pre_ada", encoding="utf-8")
    
    cp_res = cm.create_checkpoint(session_id="s1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    
    cm.prepare_mutation(ckpt_id, "shared.py")
    target.write_text("v2_post_ada", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "shared.py")
    
    # External process / user modifies shared.py AFTER post_ada state recorded
    target.write_text("v3_concurrent_user_edit", encoding="utf-8")
    
    rb_res = cm.rollback(ckpt_id)
    assert not rb_res.success
    assert rb_res.status == CheckpointStatus.ROLLBACK_BLOCKED
    assert rb_res.reason == "CONCURRENT_MODIFICATION_CONFLICT"
    assert "shared.py" in rb_res.conflicts
    # User modification must NOT be overwritten silently
    assert target.read_text(encoding="utf-8") == "v3_concurrent_user_edit"


def test_case_7_rollback_path_traversal_denied(temp_workspace: Path):
    """Caso 7: Rollback fuera del target path -> DENY/FAIL CLOSED."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    cp_res = cm.create_checkpoint(session_id="s1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    
    # Attempt capture of path outside workspace
    snip_res = cm.prepare_mutation(ckpt_id, "../outside.txt")
    assert not snip_res.success
    assert "Path safety error" in str(snip_res.error) or "outside" in str(snip_res.error)


def test_case_8_invalid_checkpoint_id(temp_workspace: Path):
    """Caso 8: Checkpoint inválido/inexistente -> no modificar workspace."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    f1 = temp_workspace / "data.txt"
    f1.write_text("important data", encoding="utf-8")
    
    rb_res = cm.rollback("invalid_ckpt_9999")
    assert not rb_res.success
    assert rb_res.status == CheckpointStatus.ROLLBACK_BLOCKED
    assert f1.read_text(encoding="utf-8") == "important data"


def test_case_9_rollback_partially_failed(temp_workspace: Path):
    """Caso 9: Rollback parcialmente fallido -> no declarar éxito (ROLLBACK_PARTIAL_FAILURE)."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    f1 = temp_workspace / "file1.txt"
    f1.write_text("content1", encoding="utf-8")
    
    cp_res = cm.create_checkpoint(session_id="s1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    
    cm.prepare_mutation(ckpt_id, "file1.txt")
    f1.write_text("content1_modified", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "file1.txt")
    
    manifest = cm.checkpoints[ckpt_id]
    # Simulate missing snapshot file reference
    rec = manifest.records["file1.txt"]
    manifest.records["file1.txt"] = FileCheckpointRecord(
        path=rec.path,
        existed_before=True,
        pre_ada_hash=rec.pre_ada_hash,
        pre_ada_size=rec.pre_ada_size,
        pre_ada_mtime=rec.pre_ada_mtime,
        snapshot_ref="non_existent_snapshot_ref.bak",
        post_ada_hash=rec.post_ada_hash,
        existed_after=True,
        operation=FileOperation.MODIFIED,
        ownership=rec.ownership,
        is_secret=False,
        is_ignored=False,
    )
    
    rb_res = cm.rollback(ckpt_id)
    assert not rb_res.success
    assert rb_res.status == CheckpointStatus.ROLLBACK_PARTIAL_FAILURE
    assert rb_res.reason == "PARTIAL_ROLLBACK_FAILURE"


def test_case_10_post_state_unknown_snapshot_unsafe(temp_workspace: Path):
    """Caso 10: Resultado ambiguo (is_post_state_unknown) -> ROLLBACK_BLOCKED."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    
    f1 = temp_workspace / "crashed_tool.py"
    f1.write_text("before crash", encoding="utf-8")
    
    cp_res = cm.create_checkpoint(session_id="s1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    
    cm.prepare_mutation(ckpt_id, "crashed_tool.py")
    f1.write_text("partially written during crash", encoding="utf-8")
    
    # Post state was unknown due to crash prior to record_post_mutation
    manifest = cm.checkpoints[ckpt_id]
    rec = manifest.records["crashed_tool.py"]
    manifest.records["crashed_tool.py"] = FileCheckpointRecord(
        path=rec.path,
        existed_before=True,
        pre_ada_hash=rec.pre_ada_hash,
        pre_ada_size=rec.pre_ada_size,
        pre_ada_mtime=rec.pre_ada_mtime,
        snapshot_ref=None, # missing snapshot ref
        post_ada_hash=None,
        existed_after=True,
        operation=FileOperation.MODIFIED,
        ownership=rec.ownership,
        is_secret=False,
        is_ignored=False,
        is_post_state_unknown=True,
    )
    
    rb_res = cm.rollback(ckpt_id)
    assert not rb_res.success
    assert rb_res.status == CheckpointStatus.ROLLBACK_BLOCKED
    assert rb_res.reason == "POST_STATE_UNKNOWN_UNSAFE_SNAPSHOT"
    assert "crashed_tool.py" in rb_res.unknown_state_files
