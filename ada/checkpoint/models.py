from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Set


class FileOperation(str, Enum):
    CREATED = "created"
    MODIFIED = "modified"
    DELETED = "deleted"
    UNTOUCHED = "untouched"


class FileOwnership(str, Enum):
    PREEXISTING_USER_CLEAN = "preexisting_user_clean"
    PREEXISTING_USER_MODIFIED = "preexisting_user_modified"
    PREEXISTING_USER_UNTRACKED = "preexisting_user_untracked"
    ADA_CREATED = "ada_created"
    ADA_MODIFIED = "ada_modified"
    ADA_DELETED = "ada_deleted"


class CheckpointStatus(str, Enum):
    CREATE = "create"
    ACTIVE = "active"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    FINALIZED = "finalized"
    ROLLING_BACK = "rolling_back"
    ROLLED_BACK = "rolled_back"
    ROLLBACK_BLOCKED = "rollback_blocked"
    ROLLBACK_PARTIAL_FAILURE = "rollback_partial_failure"


@dataclass(frozen=True)
class SnapshotResult:
    success: bool
    path: str
    snapshot_ref: Optional[str] = None
    error: Optional[str] = None


@dataclass(frozen=True)
class FileCheckpointRecord:
    path: str                          # Relative POSIX path from workspace_root
    existed_before: bool               # True if file existed prior to ADA's first touch
    pre_ada_hash: Optional[str]        # SHA-256 before ADA touched it (None if newly created by ADA)
    pre_ada_size: int                  # Size in bytes before ADA touched it
    pre_ada_mtime: int                 # mtime_ns before ADA touched it
    snapshot_ref: Optional[str]        # Reference key/path to stored pre-ADA content backup
    post_ada_hash: Optional[str]       # SHA-256 after ADA step execution (None if POST_STATE_UNKNOWN)
    existed_after: bool                # True if file exists after ADA step execution
    operation: FileOperation           # CREATED | MODIFIED | DELETED | UNTOUCHED
    ownership: FileOwnership           # Pre-existing ownership category
    is_secret: bool                    # Flagged by SecurityPolicy as sensitive/secret
    is_ignored: bool                   # Flagged as ignored (.gitignore or build artifact)
    is_post_state_unknown: bool = False # Set True if tool failed before record_post_mutation


@dataclass
class CheckpointManifest:
    checkpoint_id: str
    session_id: str
    step_id: str
    timestamp: float
    base_head_sha: Optional[str]
    status: CheckpointStatus
    records: Dict[str, FileCheckpointRecord] = field(default_factory=dict)
    mutated_paths: Set[str] = field(default_factory=set)
    pre_existing_modified: List[str] = field(default_factory=list)
    pre_existing_untracked: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class CheckpointResult:
    success: bool
    checkpoint_id: str
    manifest: Optional[CheckpointManifest] = None
    error: Optional[str] = None


@dataclass(frozen=True)
class RollbackResult:
    success: bool
    checkpoint_id: str
    status: CheckpointStatus
    restored_files: List[str] = field(default_factory=list)
    removed_files: List[str] = field(default_factory=list)
    preserved_user_files: List[str] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)
    unknown_state_files: List[str] = field(default_factory=list)
    not_restored_files: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    reason: Optional[str] = None
