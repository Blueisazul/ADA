"""
ADA Phase 0.5-G.3 Durable Execution Recovery Pipeline Subsystem.
Provides read/analyze/reconcile layer: Trajectory Projection, Evidence Collection,
Physical Reconciliation, Recovery Classification, and Recovery Decision Proposal.
"""

from ada.recovery.advisor import RecoveryAdvisor, RecoveryDecisionProposal
from ada.recovery.classification import RecoveryClassifier
from ada.recovery.errors import (
    EvidenceCollectionError,
    InvariantViolationError,
    ReconciliationConflictError,
    RecoveryPipelineError,
    TrajectoryProjectionError,
)
from ada.recovery.evidence import (
    CheckpointFact,
    EvidenceBundle,
    EvidenceCollector,
    GitFact,
    WorkspaceFact,
)
from ada.recovery.projection import (
    ExecutionAttemptProjection,
    TrajectoryProjection,
    TrajectoryProjectionEngine,
)
from ada.recovery.reconciliation import (
    ExecutionReconciliation,
    PhysicalMatchStatus,
    PhysicalReconciler,
    ReconciliationAssessment,
)

__all__ = [
    # Projection
    "TrajectoryProjectionEngine",
    "TrajectoryProjection",
    "ExecutionAttemptProjection",
    # Evidence
    "EvidenceCollector",
    "EvidenceBundle",
    "GitFact",
    "CheckpointFact",
    "WorkspaceFact",
    # Reconciliation
    "PhysicalReconciler",
    "ReconciliationAssessment",
    "ExecutionReconciliation",
    "PhysicalMatchStatus",
    # Classification
    "RecoveryClassifier",
    # Advisor
    "RecoveryAdvisor",
    "RecoveryDecisionProposal",
    # Errors
    "RecoveryPipelineError",
    "TrajectoryProjectionError",
    "EvidenceCollectionError",
    "ReconciliationConflictError",
    "InvariantViolationError",
]
