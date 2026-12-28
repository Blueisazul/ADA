"""
ADA Phase 0.5-G.3 Evidence Collection Engine.
Gathers physical workspace, Git, Checkpoint, and Verification evidence.
Strictly read-only, transient, immutable.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from ada.checkpoint.git_backend import GitWorkspaceBackend, compute_sha256
from ada.recovery.errors import EvidenceCollectionError


@dataclass(frozen=True)
class GitFact:
    """Read-only observation of VCS state."""
    is_repository: bool
    branch: str = ""
    head_sha: str = ""
    is_clean: bool = False
    uncommitted_modified: Tuple[str, ...] = ()
    uncommitted_untracked: Tuple[str, ...] = ()


@dataclass(frozen=True)
class CheckpointFact:
    """Read-only observation of Checkpoint capability."""
    manifest_exists: bool
    checkpoint_id: Optional[str] = None
    is_restorable: bool = False
    baseline_sha: Optional[str] = None
    target_paths: Tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkspaceFact:
    """Read-only observation of physical workspace file state."""
    path: str
    exists: bool
    sha256_hash: Optional[str] = None
    modified_time: Optional[float] = None
    no_mutation_evidence: bool = False


@dataclass(frozen=True)
class EvidenceBundle:
    """Immutable collection of physical evidence facts gathered for reconciliation."""
    session_id: str
    collected_at: str
    git_fact: Optional[GitFact] = None
    checkpoint_facts: Dict[str, CheckpointFact] = field(default_factory=dict)
    workspace_facts: Dict[str, WorkspaceFact] = field(default_factory=dict)
    verification_facts: Dict[str, Any] = field(default_factory=dict)


class EvidenceCollector:
    """
    Gathers physical evidence facts from workspace, VCS, CheckpointManager, and VerificationEngine.
    INVARIANTS:
    - Pure read-only operation.
    - Zero workspace, file, or VCS side-effects.
    - Gracefully handles missing Git repositories or CheckpointManagers.
    - Keeps evidence strictly distinct from CertaintyState.
    """

    def collect(
        self,
        session_id: str,
        workspace_root: Union[str, Path],
        target_paths: Optional[List[str]] = None,
        baseline_hashes: Optional[Dict[str, str]] = None,
        checkpoint_manager: Optional[Any] = None,
        verification_engine: Optional[Any] = None,
        verification_spec: Optional[Any] = None,
        project: Optional[Any] = None,
        task: Optional[Any] = None,
    ) -> EvidenceBundle:
        """
        Gathers physical evidence facts without mutating state.
        """
        ws_path = Path(workspace_root).resolve()
        collected_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

        # 1. Collect Git Fact
        git_fact: Optional[GitFact] = None
        is_git = (ws_path / ".git").exists()
        if is_git:
            git_backend = GitWorkspaceBackend(ws_path)
            head_sha = ""
            branch = ""
            uncommitted_mod: List[str] = []
            uncommitted_untracked: List[str] = []
            is_clean = True

            if hasattr(git_backend, "get_status"):
                st_res = git_backend.get_status()
                head_sha = git_backend.get_head_sha() or "" if hasattr(git_backend, "get_head_sha") else ""
                branch = git_backend.get_current_branch() or "" if hasattr(git_backend, "get_current_branch") else ""
                if getattr(st_res, "success", False) and isinstance(getattr(st_res, "output", None), list):
                    is_clean = len(st_res.output) == 0
                    for entry in st_res.output:
                        parts = str(entry).strip().split(maxsplit=1)
                        if len(parts) == 2:
                            st_code, fpath = parts
                            if st_code in ("??", "?"):
                                uncommitted_untracked.append(fpath)
                            else:
                                uncommitted_mod.append(fpath)
            elif hasattr(git_backend, "_run_git"):
                head_sha = git_backend._run_git(["rev-parse", "HEAD"]) or ""
                branch = git_backend._run_git(["rev-parse", "--abbrev-ref", "HEAD"]) or ""
                porcelain = git_backend._run_git(["status", "--porcelain"])
                if porcelain is not None:
                    lines = [ln for ln in porcelain.splitlines() if ln.strip()]
                    is_clean = len(lines) == 0
                    for ln in lines:
                        st_code = ln[:2].strip()
                        fpath = ln[3:].strip() if len(ln) > 3 else ""
                        if not fpath:
                            continue
                        if st_code in ("??", "?"):
                            uncommitted_untracked.append(fpath)
                        else:
                            uncommitted_mod.append(fpath)

            git_fact = GitFact(
                is_repository=True,
                branch=branch,
                head_sha=head_sha,
                is_clean=is_clean,
                uncommitted_modified=tuple(uncommitted_mod),
                uncommitted_untracked=tuple(uncommitted_untracked),
            )
        else:
            git_fact = GitFact(is_repository=False)

        # 2. Collect Checkpoint Facts
        checkpoint_facts: Dict[str, CheckpointFact] = {}
        if checkpoint_manager and hasattr(checkpoint_manager, "checkpoints"):
            for chk_id, manifest in checkpoint_manager.checkpoints.items():
                target_paths_list: List[str] = []
                if hasattr(manifest, "records") and isinstance(manifest.records, dict):
                    target_paths_list = list(manifest.records.keys())
                
                checkpoint_facts[chk_id] = CheckpointFact(
                    manifest_exists=True,
                    checkpoint_id=chk_id,
                    is_restorable=getattr(manifest, "is_restorable", True),
                    baseline_sha=getattr(manifest, "git_commit_sha", None),
                    target_paths=tuple(target_paths_list),
                )

        # 3. Collect Workspace Facts
        workspace_facts: Dict[str, WorkspaceFact] = {}
        base_hashes = baseline_hashes or {}
        paths_to_inspect = target_paths or []

        for p_str in paths_to_inspect:
            clean_p = str(p_str).strip()
            if not clean_p:
                continue
            
            target_f = (ws_path / clean_p).resolve()
            # Ensure path does not escape workspace boundary
            try:
                target_f.relative_to(ws_path)
            except ValueError:
                continue

            exists = target_f.exists() and target_f.is_file()
            file_hash: Optional[str] = None
            mtime: Optional[float] = None
            no_mutation = False

            if exists:
                try:
                    file_hash = compute_sha256(target_f)
                    mtime = target_f.stat().st_mtime
                except Exception:
                    file_hash = None

            if clean_p in base_hashes:
                expected_hash = base_hashes[clean_p]
                if expected_hash is None and not exists:
                    no_mutation = True
                elif expected_hash is not None and file_hash == expected_hash:
                    no_mutation = True

            workspace_facts[clean_p] = WorkspaceFact(
                path=clean_p,
                exists=exists,
                sha256_hash=file_hash,
                modified_time=mtime,
                no_mutation_evidence=no_mutation,
            )

        # 4. Collect Verification Facts
        verification_facts: Dict[str, Any] = {}
        if verification_engine and verification_spec:
            try:
                from ada.core.models import Project, Task
                eff_project = project if project is not None else Project(
                    name="ADA Workspace",
                    workspace=str(ws_path),
                )
                eff_task = task if task is not None else Task(
                    task_id=session_id or "evidence_eval",
                    project_id=eff_project.project_id,
                    title="Evidence verification",
                )
                ver_res = verification_engine.verify(
                    project=eff_project,
                    task=eff_task,
                    spec=verification_spec,
                )
                spec_id = getattr(verification_spec, "id", "spec_default")
                verification_facts[spec_id] = ver_res
                for chk in getattr(ver_res, "checks", []) or []:
                    chk_meta = getattr(chk, "metadata", None) or {}
                    crit_id = chk_meta.get("criterion_id") or getattr(chk, "criterion_id", None)
                    if crit_id:
                        verification_facts[str(crit_id)] = {
                            "criterion_id": str(crit_id),
                            "passed": bool(getattr(chk, "passed", False)),
                            "details": getattr(chk, "details", ""),
                            "check_id": getattr(chk, "check_id", ""),
                        }
            except Exception as e:
                verification_facts["error"] = str(e)

        return EvidenceBundle(
            session_id=session_id,
            collected_at=collected_at,
            git_fact=git_fact,
            checkpoint_facts=checkpoint_facts,
            workspace_facts=workspace_facts,
            verification_facts=verification_facts,
        )
