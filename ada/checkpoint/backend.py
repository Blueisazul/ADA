from abc import ABC, abstractmethod
from typing import Optional
from ada.checkpoint.models import (
    CheckpointManifest,
    CheckpointResult,
    FileCheckpointRecord,
    FileOperation,
    RollbackResult,
    SnapshotResult,
)


class AbstractCheckpointBackend(ABC):
    """Abstract interface defining the checkpoint & rollback contract for workspace backends."""

    @abstractmethod
    def create_checkpoint(self, checkpoint_id: str, session_id: str, step_id: str) -> CheckpointManifest:
        """Initialize and return a new CheckpointManifest."""
        pass

    @abstractmethod
    def prepare_mutation(self, manifest: CheckpointManifest, relative_path: str) -> SnapshotResult:
        """Perform pre-mutation validation and capture safe pre-state snapshot before tool I/O."""
        pass

    @abstractmethod
    def record_post_mutation(
        self,
        manifest: CheckpointManifest,
        relative_path: str,
        operation: FileOperation,
    ) -> FileCheckpointRecord:
        """Register post-ADA state and post_ada_hash after tool execution completes."""
        pass

    @abstractmethod
    def rollback(self, manifest: CheckpointManifest) -> RollbackResult:
        """Safely restore the workspace to pre-ADA state using the manifest."""
        pass

    @abstractmethod
    def finalize(self, manifest: CheckpointManifest) -> None:
        """Purge temporary backup snapshots when step verification passes."""
        pass

    @abstractmethod
    def discard(self, manifest: CheckpointManifest) -> None:
        """Discard manifest resources without modifying workspace files."""
        pass
