"""
ADA Phase 0.5-G.3 Trajectory Projection Engine.
Transforms an immutable append-only TrajectoryEvent stream into an operational TrajectoryProjection.
Strictly in-memory, deterministic, read-only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Set

from ada.core.models import TrajectoryEvent, TrajectoryEventType
from ada.recovery.errors import TrajectoryProjectionError


@dataclass(frozen=True)
class ExecutionAttemptProjection:
    """Operational projection of a single execution attempt."""
    execution_id: str
    action_id: str
    proposed_event: Optional[TrajectoryEvent] = None
    authorized_event: Optional[TrajectoryEvent] = None
    rejected_event: Optional[TrajectoryEvent] = None
    started_event: Optional[TrajectoryEvent] = None
    completed_event: Optional[TrajectoryEvent] = None
    observation_event: Optional[TrajectoryEvent] = None
    verification_event: Optional[TrajectoryEvent] = None
    reconciliation_event: Optional[TrajectoryEvent] = None
    is_complete: bool = False
    has_failed: bool = False
    requires_reconciliation: bool = False
    superseded_by_replan: bool = False


@dataclass(frozen=True)
class TrajectoryProjection:
    """Derived operational projection of a session's execution trajectory stream."""
    session_id: str
    last_sequence_number: int
    proposed_actions: Dict[str, TrajectoryEvent]
    execution_attempts: Dict[str, ExecutionAttemptProjection]
    completed_steps: Set[str]
    failed_steps: Set[str]
    dangling_executions: Set[str]  # Executions with STARTED but no COMPLETED
    unstarted_authorizations: Set[str]  # AUTHORIZED without STARTED
    replan_in_progress: bool = False
    plan_revision: int = 1
    active_replan_sequence: Optional[int] = None


class TrajectoryProjectionEngine:
    """
    Transforms TrajectoryEvent[] into an immutable operational TrajectoryProjection.
    INVARIANTS:
    - Pure read-only transformation.
    - Enforces strict monotonic sequence number ordering per session stream.
    - Zero side-effects on persistence or events.
    """

    def project(self, events: List[TrajectoryEvent]) -> TrajectoryProjection:
        """
        Projects a monotonically sorted list of TrajectoryEvents into a TrajectoryProjection.
        """
        if not events:
            return TrajectoryProjection(
                session_id="",
                last_sequence_number=0,
                proposed_actions={},
                execution_attempts={},
                completed_steps=set(),
                failed_steps=set(),
                dangling_executions=set(),
                unstarted_authorizations=set(),
            )

        session_id = events[0].session_id
        last_seq = 0
        proposed_actions: Dict[str, TrajectoryEvent] = {}
        attempts_builder: Dict[str, Dict[str, Any]] = {}
        completed_steps: Set[str] = set()
        failed_steps: Set[str] = set()
        replan_in_progress = False
        plan_revision = 1
        active_replan_sequence: Optional[int] = None

        for event in events:
            # Enforce strictly monotonic sequence numbers
            if event.sequence_number <= last_seq:
                raise TrajectoryProjectionError(
                    f"Non-monotonic sequence number detected: expected > {last_seq}, got {event.sequence_number} "
                    f"in session '{session_id}' for event '{event.event_id}'"
                )
            if event.session_id != session_id:
                raise TrajectoryProjectionError(
                    f"Cross-session event mismatch in stream: expected session '{session_id}', got '{event.session_id}'"
                )
            last_seq = event.sequence_number

            etype = event.event_type if isinstance(event.event_type, TrajectoryEventType) else TrajectoryEventType(event.event_type)

            # Process all 15 canonical event types
            if etype == TrajectoryEventType.ACTION_PROPOSED:
                if event.action_id:
                    proposed_actions[event.action_id] = event

            elif etype == TrajectoryEventType.ACTION_REJECTED:
                if event.action_id and event.execution_id:
                    rec = attempts_builder.setdefault(event.execution_id, {"execution_id": event.execution_id, "action_id": event.action_id})
                    rec["rejected_event"] = event
                    rec["has_failed"] = True

            elif etype == TrajectoryEventType.ACTION_AUTHORIZED:
                if event.execution_id and event.action_id:
                    rec = attempts_builder.setdefault(event.execution_id, {"execution_id": event.execution_id, "action_id": event.action_id})
                    rec["authorized_event"] = event
                    if event.action_id in proposed_actions:
                        rec["proposed_event"] = proposed_actions[event.action_id]

            elif etype == TrajectoryEventType.EXECUTION_STARTED:
                if event.execution_id and event.action_id:
                    rec = attempts_builder.setdefault(event.execution_id, {"execution_id": event.execution_id, "action_id": event.action_id})
                    rec["started_event"] = event

            elif etype == TrajectoryEventType.EXECUTION_COMPLETED:
                if event.execution_id and event.action_id:
                    rec = attempts_builder.setdefault(event.execution_id, {"execution_id": event.execution_id, "action_id": event.action_id})
                    rec["completed_event"] = event
                    exit_code = event.payload.get("exit_code") if isinstance(event.payload, dict) else None
                    if exit_code is not None and exit_code != 0:
                        rec["has_failed"] = True

            elif etype == TrajectoryEventType.OBSERVATION_RECORDED:
                if event.execution_id and event.action_id:
                    rec = attempts_builder.setdefault(event.execution_id, {"execution_id": event.execution_id, "action_id": event.action_id})
                    rec["observation_event"] = event

            elif etype == TrajectoryEventType.VERIFICATION_COMPLETED:
                if event.execution_id and event.action_id:
                    rec = attempts_builder.setdefault(event.execution_id, {"execution_id": event.execution_id, "action_id": event.action_id})
                    rec["verification_event"] = event

            elif etype == TrajectoryEventType.STEP_COMPLETED:
                step_id = event.payload.get("step_id") if isinstance(event.payload, dict) else None
                if step_id:
                    completed_steps.add(str(step_id))

            elif etype == TrajectoryEventType.STEP_FAILED:
                step_id = event.payload.get("step_id") if isinstance(event.payload, dict) else None
                if step_id:
                    failed_steps.add(str(step_id))

            elif etype in (TrajectoryEventType.ROLLBACK_STARTED, TrajectoryEventType.ROLLBACK_COMPLETED):
                if event.execution_id and event.action_id:
                    rec = attempts_builder.setdefault(event.execution_id, {"execution_id": event.execution_id, "action_id": event.action_id})
                    rec["requires_reconciliation"] = True

            elif etype == TrajectoryEventType.REPLAN_STARTED:
                replan_in_progress = True
                active_replan_sequence = event.sequence_number
                # Mark active uncompleted attempts as superseded by replan
                for exec_id, rec in attempts_builder.items():
                    if not rec.get("completed_event"):
                        rec["superseded_by_replan"] = True

            elif etype == TrajectoryEventType.REPLAN_COMPLETED:
                replan_in_progress = False
                plan_revision += 1

            elif etype == TrajectoryEventType.RECONCILIATION_REQUIRED:
                if event.execution_id and event.action_id:
                    rec = attempts_builder.setdefault(event.execution_id, {"execution_id": event.execution_id, "action_id": event.action_id})
                    rec["requires_reconciliation"] = True

            elif etype == TrajectoryEventType.RECONCILIATION_COMPLETED:
                if event.execution_id and event.action_id:
                    rec = attempts_builder.setdefault(event.execution_id, {"execution_id": event.execution_id, "action_id": event.action_id})
                    rec["reconciliation_event"] = event

        # Build final frozen execution attempt projections & classify dangling/unstarted
        final_attempts: Dict[str, ExecutionAttemptProjection] = {}
        dangling_executions: Set[str] = set()
        unstarted_authorizations: Set[str] = set()

        for exec_id, b in attempts_builder.items():
            started = b.get("started_event")
            completed = b.get("completed_event")
            authorized = b.get("authorized_event")

            is_complete = bool(completed is not None and not b.get("has_failed"))
            
            if started is not None and completed is None:
                dangling_executions.add(exec_id)

            if authorized is not None and started is None:
                unstarted_authorizations.add(exec_id)

            proj = ExecutionAttemptProjection(
                execution_id=exec_id,
                action_id=b["action_id"],
                proposed_event=b.get("proposed_event"),
                authorized_event=authorized,
                rejected_event=b.get("rejected_event"),
                started_event=started,
                completed_event=completed,
                observation_event=b.get("observation_event"),
                verification_event=b.get("verification_event"),
                reconciliation_event=b.get("reconciliation_event"),
                is_complete=is_complete,
                has_failed=bool(b.get("has_failed")),
                requires_reconciliation=bool(b.get("requires_reconciliation")),
                superseded_by_replan=bool(b.get("superseded_by_replan")),
            )
            final_attempts[exec_id] = proj

        return TrajectoryProjection(
            session_id=session_id,
            last_sequence_number=last_seq,
            proposed_actions=proposed_actions,
            execution_attempts=final_attempts,
            completed_steps=completed_steps,
            failed_steps=failed_steps,
            dangling_executions=dangling_executions,
            unstarted_authorizations=unstarted_authorizations,
            replan_in_progress=replan_in_progress,
            plan_revision=plan_revision,
            active_replan_sequence=active_replan_sequence,
        )
