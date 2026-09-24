"""
ADA Phase 0.5-G.3 Recovery Advisor Engine.
Consumes CertaintyState, ReconciliationAssessment, CheckpointFact, and ToolDefinition to emit RecoveryDecisionProposal.
Strictly read-only proposal engine. Does NOT execute recovery actions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ada.core.models import CertaintyState, RecoveryAction, RecoveryDecision
from ada.recovery.errors import InvariantViolationError
from ada.recovery.evidence import CheckpointFact
from ada.recovery.reconciliation import ExecutionReconciliation
from ada.tools.definitions import ToolDefinition


@dataclass(frozen=True)
class RecoveryDecisionProposal:
    """
    Derived proposal object recommending a recovery decision.
    INVARIANT: Proposal ONLY. Does NOT execute side-effects or authorize actions.
    """
    session_id: str
    execution_id: str
    proposed_decision: RecoveryDecision
    certainty_state: CertaintyState
    rationale: str
    requires_human_approval: bool = True
    is_executable_by_g3: bool = False

    def __post_init__(self) -> None:
        if self.is_executable_by_g3:
            raise InvariantViolationError(
                "Invariant Violation: G.3 RecoveryAdvisor proposals must NEVER be marked as executable within G.3 layer."
            )


class RecoveryAdvisor:
    """
    Evaluates CertaintyState and physical capabilities to propose a RecoveryDecision.
    INVARIANTS:
    - Pure advisory layer.
    - Zero execution, tool dispatch, runtime calls, or file mutations.
    - Conservative bias: prefers RECONCILE or HUMAN_INTERVENTION when state is uncertain.
    """

    def advise(
        self,
        session_id: str,
        execution_id: str,
        certainty: CertaintyState,
        reconciliation: ExecutionReconciliation,
        checkpoint_fact: Optional[CheckpointFact] = None,
        tool_def: Optional[ToolDefinition] = None,
    ) -> RecoveryDecisionProposal:
        """
        Generates a RecoveryDecisionProposal based on certainty state and physical evidence.
        """
        # Conservative Decision Mapping
        if certainty == CertaintyState.KNOWN_SUCCESS:
            action = RecoveryAction.CONTINUE
            rationale = "Execution and physical workspace state deterministically verified as successful."
            requires_human = False

        elif certainty == CertaintyState.INFERRED_SUCCESS:
            action = RecoveryAction.RECONCILE
            rationale = "Physical evidence indicates success, but completion logging was interrupted. Reconcile stream before proceeding."
            requires_human = False

        elif certainty == CertaintyState.UNKNOWN_PHYSICAL_STATE:
            # Check if tool is read-only
            is_read_only = False
            if tool_def and not tool_def.is_mutating:
                is_read_only = True

            if is_read_only and reconciliation.baseline_unchanged:
                action = RecoveryAction.RETRY
                rationale = "Execution state unknown, but tool is non-mutating and workspace baseline is unchanged. Retry is safe."
                requires_human = False
            else:
                action = RecoveryAction.RECONCILE
                rationale = "Physical workspace state is unknown. Physical reconciliation and verification required."
                requires_human = True

        elif certainty == CertaintyState.CONFLICTING_PHYSICAL_STATE:
            if checkpoint_fact and checkpoint_fact.manifest_exists and checkpoint_fact.is_restorable:
                action = RecoveryAction.ROLLBACK
                rationale = "Physical workspace contains conflicting/partial mutations. Restorable checkpoint exists, but human confirmation required."
                requires_human = True
            else:
                action = RecoveryAction.HUMAN_INTERVENTION
                rationale = "Physical workspace contains unverified conflicts and no restorable checkpoint exists. Human intervention required."
                requires_human = True

        elif certainty == CertaintyState.KNOWN_FAILURE:
            action = RecoveryAction.REPLAN
            rationale = "Execution failed. Replan or retry step."
            requires_human = True

        else:
            action = RecoveryAction.RECONCILE
            rationale = "Default conservative policy: physical reconciliation required."
            requires_human = True

        decision = RecoveryDecision(
            action=action,
            rationale=rationale,
            requires_reauthorization=True,
        )

        return RecoveryDecisionProposal(
            session_id=session_id,
            execution_id=execution_id,
            proposed_decision=decision,
            certainty_state=certainty,
            rationale=rationale,
            requires_human_approval=requires_human,
            is_executable_by_g3=False,
        )
