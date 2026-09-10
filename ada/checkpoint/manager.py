import os

from pathlib import Path

import time

import uuid

from typing import Any, Dict, List, Optional


from ada.checkpoint.backend import AbstractCheckpointBackend

from ada.checkpoint.file_backend import FileSnapshotBackend

from ada.checkpoint.git_backend import GitWorkspaceBackend

from ada.checkpoint.models import (

    CheckpointManifest,

    CheckpointResult,

    CheckpointStatus,

    FileCheckpointRecord,

    FileOperation,

    RollbackResult,

    SnapshotResult,

)

from ada.events.models import Event

from ada.events.types import EventType




class CheckpointManager:

    """

    Facade for managing workspace state checkpoints and safe rollbacks.

    Manages workspace file state exclusively without planner or verification logic.

    """


    def __init__(

        self,

        workspace_root: Path,

        event_stream: Optional[Any] = None,

        backend_override: Optional[AbstractCheckpointBackend] = None,

    ) -> None:

        self.workspace_root = Path(workspace_root).resolve()

        self.event_stream = event_stream

        self.checkpoints: Dict[str, CheckpointManifest] = {}

        self.active_checkpoint_id: Optional[str] = None


        if backend_override:

            self.backend = backend_override

        else:

            is_git = (self.workspace_root / ".git").exists()

            if is_git:

                self.backend = GitWorkspaceBackend(self.workspace_root)

            else:

                self.backend = FileSnapshotBackend(self.workspace_root)


    def _emit(self, event_type: EventType, session_id: str, payload: Dict[str, Any]) -> None:

        if self.event_stream and hasattr(self.event_stream, "publish"):

            try:

                self.event_stream.publish(

                    Event.create(

                        session_id=session_id,

                        event_type=event_type,

                        payload=payload,

                    )

                )

            except Exception:

                pass


    def create_checkpoint(self, session_id: str = "", step_id: str = "") -> CheckpointResult:

        checkpoint_id = f"cp_{uuid.uuid4().hex[:8]}"

        try:

            manifest = self.backend.create_checkpoint(checkpoint_id, session_id, step_id)

            self.checkpoints[checkpoint_id] = manifest

            self.active_checkpoint_id = checkpoint_id


            self._emit(

                EventType.CHECKPOINT_CREATED,

                session_id,

                {

                    "checkpoint_id": checkpoint_id,

                    "step_id": step_id,

                    "base_head_sha": manifest.base_head_sha,

                },

            )

            return CheckpointResult(success=True, checkpoint_id=checkpoint_id, manifest=manifest)

        except Exception as ex:

            return CheckpointResult(success=False, checkpoint_id=checkpoint_id, error=str(ex))


    def prepare_mutation(self, checkpoint_id: Optional[str] = None, path: str = "") -> SnapshotResult:

        cp_id = checkpoint_id or self.active_checkpoint_id

        if not cp_id or cp_id not in self.checkpoints:

            # No active checkpoint; allow mutation without checkpoint tracking

            return SnapshotResult(success=True, path=path, snapshot_ref=None)


        manifest = self.checkpoints[cp_id]

        manifest.status = CheckpointStatus.EXECUTING

        return self.backend.prepare_mutation(manifest, path)


    def record_post_mutation(

        self,

        checkpoint_id: Optional[str] = None,

        path: str = "",

        operation: FileOperation = FileOperation.MODIFIED,

    ) -> Optional[FileCheckpointRecord]:

        cp_id = checkpoint_id or self.active_checkpoint_id

        if not cp_id or cp_id not in self.checkpoints:

            return None


        manifest = self.checkpoints[cp_id]

        return self.backend.record_post_mutation(manifest, path, operation)


    def rollback(self, checkpoint_id: Optional[str] = None) -> RollbackResult:

        cp_id = checkpoint_id or self.active_checkpoint_id

        if not cp_id or cp_id not in self.checkpoints:

            return RollbackResult(

                success=False,

                checkpoint_id=cp_id or "",

                status=CheckpointStatus.ROLLBACK_BLOCKED,

                reason="NO_ACTIVE_CHECKPOINT",

            )


        manifest = self.checkpoints[cp_id]

        self._emit(

            EventType.ROLLBACK_STARTED,

            manifest.session_id,

            {"checkpoint_id": cp_id, "step_id": manifest.step_id},

        )


        res = self.backend.rollback(manifest)


        if res.success:

            self._emit(

                EventType.ROLLBACK_COMPLETED,

                manifest.session_id,

                {

                    "checkpoint_id": cp_id,

                    "restored_count": len(res.restored_files),

                    "removed_count": len(res.removed_files),

                },

            )

        else:

            self._emit(

                EventType.ROLLBACK_BLOCKED,

                manifest.session_id,

                {

                    "checkpoint_id": cp_id,

                    "reason": res.reason,

                    "conflicts": res.conflicts,

                    "unknown_state": res.unknown_state_files,

                },

            )


        return res


    def finalize(self, checkpoint_id: Optional[str] = None) -> None:

        cp_id = checkpoint_id or self.active_checkpoint_id

        if not cp_id or cp_id not in self.checkpoints:

            return


        manifest = self.checkpoints[cp_id]

        self.backend.finalize(manifest)

        if self.active_checkpoint_id == cp_id:

            self.active_checkpoint_id = None


    def discard(self, checkpoint_id: Optional[str] = None) -> None:

        cp_id = checkpoint_id or self.active_checkpoint_id

        if not cp_id or cp_id not in self.checkpoints:

            return


        manifest = self.checkpoints[cp_id]

        self.backend.discard(manifest)

        if self.active_checkpoint_id == cp_id:

            self.active_checkpoint_id = None


    def get_active_checkpoint(self) -> Optional[CheckpointManifest]:

        if self.active_checkpoint_id and self.active_checkpoint_id in self.checkpoints:

            return self.checkpoints[self.active_checkpoint_id]

        return None

