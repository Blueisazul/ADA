import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Dict, List, Optional, Tuple

from ada.checkpoint.backend import AbstractCheckpointBackend
from ada.checkpoint.models import (
    CheckpointManifest,
    CheckpointStatus,
    FileCheckpointRecord,
    FileOperation,
    FileOwnership,
    RollbackResult,
    SnapshotResult,
)


def is_secret_path(relative_path: str) -> bool:
    p = Path(relative_path)
    name = p.name.lower()
    if name.startswith(".env") or name == "credentials.json":
        return True
    if name.endswith(".pem") or name.endswith(".key"):
        return True
    return False


def is_ignored_path(relative_path: str) -> bool:
    parts = [pt.lower() for pt in Path(relative_path).parts]
    ignored = {".git", ".venv", "node_modules", "build", "dist", "__pycache__"}
    return any(part in ignored for part in parts)


def compute_sha256(path: Path) -> Optional[str]:
    if not path.exists() or not path.is_file():
        return None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except Exception:
        return None


def validate_path_safety(workspace_root: Path, relative_path: str) -> Path:
    raw = str(relative_path).replace("\\", "/").strip()
    if not raw:
        raise ValueError("Path must be a non-empty string")
    parts = raw.split("/")
    if ".." in parts:
        raise PermissionError(f"Path traversal sequence '..' detected in '{relative_path}'")

    resolved_root = workspace_root.resolve()
    target = (resolved_root / Path(raw)).resolve(strict=False)

    if target != resolved_root and resolved_root not in target.parents:
        raise PermissionError(f"Path '{relative_path}' escapes workspace boundary '{workspace_root}'")

    if target.is_symlink():
        raise PermissionError(f"Symlinks are not supported in MVP: '{relative_path}'")

    return target


class GitWorkspaceBackend(AbstractCheckpointBackend):
    """
    Checkpoint backend for Git workspaces.
    Uses Git ONLY for repository inspection (HEAD SHA, status, tracked/untracked metadata).
    NEVER uses git restore, git reset, or git clean for working tree restoration.
    """

    def __init__(self, workspace_root: Path, backup_root: Optional[Path] = None) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.backup_root = Path(backup_root).resolve() if backup_root else (self.workspace_root / ".ada" / "backups")

    def _run_git(self, args: List[str]) -> Optional[str]:
        try:
            res = subprocess.run(
                ["git"] + args,
                cwd=self.workspace_root,
                capture_output=True,
                text=True,
                check=True,
            )
            return res.stdout.strip()
        except Exception:
            return None

    def create_checkpoint(self, checkpoint_id: str, session_id: str, step_id: str) -> CheckpointManifest:
        base_head_sha = self._run_git(["rev-parse", "HEAD"])
        status_output = self._run_git(["status", "--porcelain=v1"]) or ""

        pre_existing_modified: List[str] = []
        pre_existing_untracked: List[str] = []

        for line in status_output.splitlines():
            if len(line) >= 4:
                code = line[:2]
                path_str = line[3:].strip()
                if code == "??" or code.startswith("?"):
                    pre_existing_untracked.append(path_str)
                else:
                    pre_existing_modified.append(path_str)

        return CheckpointManifest(
            checkpoint_id=checkpoint_id,
            session_id=session_id,
            step_id=step_id,
            timestamp=time.time(),
            base_head_sha=base_head_sha,
            status=CheckpointStatus.ACTIVE,
            pre_existing_modified=pre_existing_modified,
            pre_existing_untracked=pre_existing_untracked,
        )

    def prepare_mutation(self, manifest: CheckpointManifest, relative_path: str) -> SnapshotResult:
        rel_posix = str(Path(relative_path)).replace("\\", "/")
        try:
            target_path = validate_path_safety(self.workspace_root, rel_posix)
        except Exception as ex:
            return SnapshotResult(success=False, path=rel_posix, error=f"Path safety error: {ex}")

        # Check for secrets
        is_secret = is_secret_path(rel_posix)
        if is_secret:
            return SnapshotResult(
                success=False,
                path=rel_posix,
                error="MUTATION_BLOCKED_SECRET_BACKUP_FORBIDDEN",
            )

        # Check if already captured in this step
        if rel_posix in manifest.mutated_paths:
            rec = manifest.records.get(rel_posix)
            ref = rec.snapshot_ref if rec else None
            return SnapshotResult(success=True, path=rel_posix, snapshot_ref=ref)

        existed_before = target_path.exists() and target_path.is_file()
        storage_dir = self.backup_root / manifest.checkpoint_id

        if not existed_before:
            # File does not exist yet; mark as newly created by ADA
            manifest.mutated_paths.add(rel_posix)
            ownership = FileOwnership.ADA_CREATED
            rec = FileCheckpointRecord(
                path=rel_posix,
                existed_before=False,
                pre_ada_hash=None,
                pre_ada_size=0,
                pre_ada_mtime=0,
                snapshot_ref=None,
                post_ada_hash=None,
                existed_after=True,
                operation=FileOperation.CREATED,
                ownership=ownership,
                is_secret=is_secret,
                is_ignored=is_ignored_path(rel_posix),
                is_post_state_unknown=True,
            )
            manifest.records[rel_posix] = rec
            return SnapshotResult(success=True, path=rel_posix, snapshot_ref=None)

        # File exists; perform Hash Validation Loop (up to 3 retries)
        snapshot_ref = None
        hash_before = None
        size_before = 0
        mtime_before = 0

        for attempt in range(1, 4):
            try:
                st = target_path.stat()
                mtime_before = st.st_mtime_ns
                size_before = st.st_size
                content_before = target_path.read_bytes()
                hash_before = hashlib.sha256(content_before).hexdigest()

                storage_dir.mkdir(parents=True, exist_ok=True)
                snapshot_file = storage_dir / f"{hash_before}.bak"
                snapshot_file.write_bytes(content_before)
                snapshot_ref = str(snapshot_file)

                # Re-verify post read
                st2 = target_path.stat()
                content_after = target_path.read_bytes()
                hash_after = hashlib.sha256(content_after).hexdigest()

                if (hash_before, size_before, mtime_before) == (hash_after, st2.st_size, st2.st_mtime_ns):
                    break
            except Exception as ex:
                if attempt == 3:
                    return SnapshotResult(
                        success=False,
                        path=rel_posix,
                        error=f"Snapshot capture failed: {ex}",
                    )

        # Determine ownership
        if rel_posix in manifest.pre_existing_modified:
            ownership = FileOwnership.PREEXISTING_USER_MODIFIED
        elif rel_posix in manifest.pre_existing_untracked:
            ownership = FileOwnership.PREEXISTING_USER_UNTRACKED
        else:
            ownership = FileOwnership.PREEXISTING_USER_CLEAN

        manifest.mutated_paths.add(rel_posix)
        rec = FileCheckpointRecord(
            path=rel_posix,
            existed_before=True,
            pre_ada_hash=hash_before,
            pre_ada_size=size_before,
            pre_ada_mtime=mtime_before,
            snapshot_ref=snapshot_ref,
            post_ada_hash=None,
            existed_after=True,
            operation=FileOperation.MODIFIED,
            ownership=ownership,
            is_secret=is_secret,
            is_ignored=is_ignored_path(rel_posix),
            is_post_state_unknown=True,
        )
        manifest.records[rel_posix] = rec
        return SnapshotResult(success=True, path=rel_posix, snapshot_ref=snapshot_ref)

    def record_post_mutation(
        self,
        manifest: CheckpointManifest,
        relative_path: str,
        operation: FileOperation,
    ) -> FileCheckpointRecord:
        rel_posix = str(Path(relative_path)).replace("\\", "/")
        target_path = self.workspace_root / Path(rel_posix)
        existed_after = target_path.exists() and target_path.is_file()
        post_ada_hash = compute_sha256(target_path) if existed_after else None

        existing_rec = manifest.records.get(rel_posix)
        existed_before = existing_rec.existed_before if existing_rec else False
        pre_ada_hash = existing_rec.pre_ada_hash if existing_rec else None
        pre_ada_size = existing_rec.pre_ada_size if existing_rec else 0
        pre_ada_mtime = existing_rec.pre_ada_mtime if existing_rec else 0
        snapshot_ref = existing_rec.snapshot_ref if existing_rec else None
        ownership = existing_rec.ownership if existing_rec else (
            FileOwnership.ADA_CREATED if operation == FileOperation.CREATED else FileOwnership.ADA_MODIFIED
        )

        rec = FileCheckpointRecord(
            path=rel_posix,
            existed_before=existed_before,
            pre_ada_hash=pre_ada_hash,
            pre_ada_size=pre_ada_size,
            pre_ada_mtime=pre_ada_mtime,
            snapshot_ref=snapshot_ref,
            post_ada_hash=post_ada_hash,
            existed_after=existed_after,
            operation=operation,
            ownership=ownership,
            is_secret=is_secret_path(rel_posix),
            is_ignored=is_ignored_path(rel_posix),
            is_post_state_unknown=False,
        )
        manifest.records[rel_posix] = rec
        return rec

    def rollback(self, manifest: CheckpointManifest) -> RollbackResult:
        manifest.status = CheckpointStatus.ROLLING_BACK

        # Check 1: HEAD SHA validation
        current_head = self._run_git(["rev-parse", "HEAD"])
        if manifest.base_head_sha and current_head and (current_head != manifest.base_head_sha):
            manifest.status = CheckpointStatus.ROLLBACK_BLOCKED
            return RollbackResult(
                success=False,
                checkpoint_id=manifest.checkpoint_id,
                status=CheckpointStatus.ROLLBACK_BLOCKED,
                reason="HEAD_CHANGED",
                errors=[f"Base HEAD ({manifest.base_head_sha}) != Current HEAD ({current_head})"],
            )

        conflicts: List[str] = []
        unknown_state_files: List[str] = []

        # Check 2 & Check 3: Current Hash Validation for mutated paths
        for rel_path, rec in manifest.records.items():
            target_file = self.workspace_root / Path(rel_path)
            current_hash = compute_sha256(target_file)

            if rec.is_post_state_unknown:
                if rec.existed_before and (not rec.snapshot_ref or not Path(rec.snapshot_ref).exists()):
                    unknown_state_files.append(rel_path)
            else:
                if rec.operation in (FileOperation.MODIFIED, FileOperation.CREATED):
                    if current_hash != rec.post_ada_hash:
                        conflicts.append(rel_path)
                elif rec.operation == FileOperation.DELETED:
                    if current_hash is not None:
                        conflicts.append(rel_path)


        if conflicts or unknown_state_files:
            manifest.status = CheckpointStatus.ROLLBACK_BLOCKED
            reason = "CONCURRENT_MODIFICATION_CONFLICT" if conflicts else "POST_STATE_UNKNOWN_UNSAFE_SNAPSHOT"
            return RollbackResult(
                success=False,
                checkpoint_id=manifest.checkpoint_id,
                status=CheckpointStatus.ROLLBACK_BLOCKED,
                conflicts=conflicts,
                unknown_state_files=unknown_state_files,
                reason=reason,
            )

        restored_files: List[str] = []
        removed_files: List[str] = []
        preserved_user_files: List[str] = []
        not_restored_files: List[str] = []
        errors: List[str] = []

        # Selective deterministic restoration directly from snapshots (0 git restore)
        for rel_path, rec in manifest.records.items():
            target_file = self.workspace_root / Path(rel_path)
            try:
                if rec.operation == FileOperation.CREATED or rec.ownership == FileOwnership.ADA_CREATED:
                    if target_file.exists():
                        target_file.unlink()
                        removed_files.append(rel_path)
                elif rec.existed_before and rec.snapshot_ref:
                    snapshot_p = Path(rec.snapshot_ref)
                    if snapshot_p.exists():
                        target_file.parent.mkdir(parents=True, exist_ok=True)
                        target_file.write_bytes(snapshot_p.read_bytes())
                        restored_files.append(rel_path)
                    else:
                        errors.append(f"Snapshot missing for {rel_path}")
                        not_restored_files.append(rel_path)
            except Exception as ex:
                errors.append(f"{rel_path}: {ex}")
                not_restored_files.append(rel_path)

        if errors or not_restored_files:
            manifest.status = CheckpointStatus.ROLLBACK_PARTIAL_FAILURE
            return RollbackResult(
                success=False,
                checkpoint_id=manifest.checkpoint_id,
                status=CheckpointStatus.ROLLBACK_PARTIAL_FAILURE,
                restored_files=restored_files,
                removed_files=removed_files,
                preserved_user_files=preserved_user_files,
                not_restored_files=not_restored_files,
                errors=errors,
                reason="PARTIAL_ROLLBACK_FAILURE",
            )

        manifest.status = CheckpointStatus.ROLLED_BACK
        return RollbackResult(
            success=True,
            checkpoint_id=manifest.checkpoint_id,
            status=CheckpointStatus.ROLLED_BACK,
            restored_files=restored_files,
            removed_files=removed_files,
            preserved_user_files=preserved_user_files,
        )

    def finalize(self, manifest: CheckpointManifest) -> None:
        manifest.status = CheckpointStatus.FINALIZED
        storage_dir = self.backup_root / manifest.checkpoint_id
        if storage_dir.exists():
            shutil.rmtree(storage_dir, ignore_errors=True)

    def discard(self, manifest: CheckpointManifest) -> None:
        manifest.status = CheckpointStatus.FINALIZED
        storage_dir = self.backup_root / manifest.checkpoint_id
        if storage_dir.exists():
            shutil.rmtree(storage_dir, ignore_errors=True)
