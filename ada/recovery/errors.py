"""
Typed G.3 Durable Execution Recovery Pipeline Errors.
Enforces strict fail-closed boundary exceptions for G.3 read/analyze/reconcile layer.
"""

class RecoveryPipelineError(Exception):
    """Base exception for G.3 durable recovery pipeline errors."""
    pass


class TrajectoryProjectionError(RecoveryPipelineError):
    """Raised when trajectory stream contains non-monotonic or corrupted event sequences."""
    pass


class EvidenceCollectionError(RecoveryPipelineError):
    """Raised when physical workspace, Git, or verification evidence cannot be collected."""
    pass


class ReconciliationConflictError(RecoveryPipelineError):
    """Raised when historical trajectory and physical evidence irreconcilably conflict."""
    pass


class InvariantViolationError(RecoveryPipelineError):
    """Raised if any G.3 component attempts unauthorized execution or state mutation."""
    pass
