"""
ADA Phase 0.5-G.3 Physical Reconciliation Layer.
Compares historical trajectory projection against gathered physical evidence.
Does NOT select recovery actions or execute side-effects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple

from ada.recovery.evidence import EvidenceBundle
from ada.recovery.projection import ExecutionAttemptProjection, TrajectoryProjection


class PhysicalMatchStatus(str, Enum):
    """Physical state reconciliation match status."""
    KNOWN = "KNOWN"
    INFERRED = "INFERRED"
    UNKNOWN = "UNKNOWN"
    CONFLICTING = "CONFLICTING"


@dataclass(frozen=True)
class ExecutionReconciliation:
    """Reconciliation result for a single execution attempt."""
    execution_id: str
    action_id: str
    historical_status: str
    physical_match: PhysicalMatchStatus
    baseline_unchanged: bool
    physical_mutation_detected: bool
    verification_passed: Optional[bool]
    reconciliation_notes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ReconciliationAssessment:
    """Overall physical reconciliation assessment for a session."""
    session_id: str
    overall_match: PhysicalMatchStatus
    execution_reconciliations: Dict[str, ExecutionReconciliation]
    has_conflicts: bool = False


class PhysicalReconciler:
    """
    Compares historical TrajectoryProjection against physical EvidenceBundle.
    INVARIANTS:
    - Pure read-only analysis.
    - Preserves distinction between process outcome and physical workspace state.
    - Zero side-effects or execution dispatch.
    """

    def reconcile(
        self,
        projection: TrajectoryProjection,
        evidence: EvidenceBundle,
    ) -> ReconciliationAssessment:
        """
        Reconciles historical stream projection against current physical evidence.
        """
        session_id = projection.session_id or evidence.session_id
        reconciliations: Dict[str, ExecutionReconciliation] = {}
        has_conflicts = False

        # Process each execution attempt in projection
        for exec_id, attempt_proj in projection.execution_attempts.items():
            notes: List[str] = []

            # Determine historical status string
            if attempt_proj.completed_event is not None:
                if attempt_proj.has_failed:
                    hist_status = "FAILED"
                else:
                    hist_status = "COMPLETED"
            elif attempt_proj.started_event is not None:
                hist_status = "STARTED"
            elif attempt_proj.authorized_event is not None:
                hist_status = "AUTHORIZED"
            elif attempt_proj.rejected_event is not None:
                hist_status = "REJECTED"
            elif attempt_proj.proposed_event is not None:
                hist_status = "PROPOSED"
            else:
                hist_status = "UNKNOWN"

            # Check workspace physical evidence
            baseline_unchanged = True
            physical_mutation_detected = False

            if evidence.workspace_facts:
                for path, wfact in evidence.workspace_facts.items():
                    if wfact.no_mutation_evidence:
                        notes.append(f"Workspace path '{path}' baseline unchanged")
                    else:
                        baseline_unchanged = False
                        physical_mutation_detected = True
                        notes.append(f"Workspace path '{path}' mutation detected")
            else:
                # If no workspace facts collected, baseline_unchanged remains True, mutation False
                notes.append("No target workspace facts inspected")

            # Check Git evidence
            if evidence.git_fact and evidence.git_fact.is_repository:
                if not evidence.git_fact.is_clean:
                    notes.append(f"Git working tree dirty: {len(evidence.git_fact.uncommitted_modified)} modified, {len(evidence.git_fact.uncommitted_untracked)} untracked")

            # Check Verification evidence
            verification_passed: Optional[bool] = None
            if evidence.verification_facts:
                for spec_id, vres in evidence.verification_facts.items():
                    if spec_id == "error":
                        verification_passed = False
                        notes.append(f"Verification engine error: {vres}")
                    elif hasattr(vres, "passed"):
                        v_ok = bool(getattr(vres, "passed"))
                        verification_passed = v_ok
                        notes.append(f"Verification spec '{spec_id}' passed={v_ok}")

            # Assign PhysicalMatchStatus
            if verification_passed is False:
                match_status = PhysicalMatchStatus.CONFLICTING
                has_conflicts = True
                notes.append("Physical verification failed")

            elif hist_status == "COMPLETED" and verification_passed is True:
                match_status = PhysicalMatchStatus.KNOWN
                notes.append("Verified physical success matching historical completion")

            elif hist_status == "STARTED" and physical_mutation_detected and verification_passed is True:
                match_status = PhysicalMatchStatus.INFERRED
                notes.append("Physical changes verified despite missing completion log")

            elif hist_status in ("PROPOSED", "AUTHORIZED", "STARTED") and baseline_unchanged and not physical_mutation_detected:
                match_status = PhysicalMatchStatus.UNKNOWN
                notes.append("Execution unconfirmed; workspace baseline unchanged")

            elif hist_status == "FAILED" and physical_mutation_detected:
                match_status = PhysicalMatchStatus.CONFLICTING
                has_conflicts = True
                notes.append("Process exit code non-zero but physical mutations detected")

            else:
                match_status = PhysicalMatchStatus.UNKNOWN
                notes.append("Physical state unconfirmed")

            reconciliations[exec_id] = ExecutionReconciliation(
                execution_id=exec_id,
                action_id=attempt_proj.action_id,
                historical_status=hist_status,
                physical_match=match_status,
                baseline_unchanged=baseline_unchanged,
                physical_mutation_detected=physical_mutation_detected,
                verification_passed=verification_passed,
                reconciliation_notes=tuple(notes),
            )

        # Determine overall match
        if has_conflicts:
            overall_match = PhysicalMatchStatus.CONFLICTING
        elif any(r.physical_match == PhysicalMatchStatus.KNOWN for r in reconciliations.values()):
            overall_match = PhysicalMatchStatus.KNOWN
        elif any(r.physical_match == PhysicalMatchStatus.INFERRED for r in reconciliations.values()):
            overall_match = PhysicalMatchStatus.INFERRED
        else:
            overall_match = PhysicalMatchStatus.UNKNOWN

        return ReconciliationAssessment(
            session_id=session_id,
            overall_match=overall_match,
            execution_reconciliations=reconciliations,
            has_conflicts=has_conflicts,
        )
