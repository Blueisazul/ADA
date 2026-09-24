"""
ADA Phase 0.5-G.3 Recovery Classifier Engine.
Classifies PhysicalReconciler output into canonical CertaintyState enum values.
Strictly deterministic, rule-based, no LLM.
"""

from __future__ import annotations

from typing import Optional

from ada.core.models import CertaintyState
from ada.recovery.reconciliation import ExecutionReconciliation, PhysicalMatchStatus
from ada.tools.definitions import ToolDefinition


class RecoveryClassifier:
    """
    Classifies an ExecutionReconciliation into a canonical CertaintyState.
    INVARIANTS:
    - Pure, deterministic function.
    - Zero side-effects.
    - Follows non-negotiable rules A through G.
    """

    def classify(
        self,
        reconciliation: ExecutionReconciliation,
        tool_def: Optional[ToolDefinition] = None,
    ) -> CertaintyState:
        """
        Maps ExecutionReconciliation to canonical CertaintyState.
        """
        hist_status = reconciliation.historical_status
        match_status = reconciliation.physical_match
        baseline_unchanged = reconciliation.baseline_unchanged
        mutation_detected = reconciliation.physical_mutation_detected
        v_passed = reconciliation.verification_passed

        # Rule A: PROPOSED / AUTHORIZED without EXECUTION_STARTED
        if hist_status in ("PROPOSED", "AUTHORIZED"):
            # Physical execution may have occurred before durable EXECUTION_STARTED
            return CertaintyState.UNKNOWN_PHYSICAL_STATE

        # Rule B & E: EXECUTION_STARTED without EXECUTION_COMPLETED
        if hist_status == "STARTED":
            if mutation_detected and v_passed is True:
                # Physical verification genuinely establishes expected result
                return CertaintyState.INFERRED_SUCCESS
            elif mutation_detected and v_passed is False:
                return CertaintyState.CONFLICTING_PHYSICAL_STATE
            else:
                # Missing completion event + baseline unchanged or unverified process -> UNKNOWN_PHYSICAL_STATE
                # NEVER INFERRED_FAILURE merely because baseline is unchanged!
                return CertaintyState.UNKNOWN_PHYSICAL_STATE

        # Rule C & D: EXECUTION_COMPLETED
        if hist_status == "COMPLETED":
            if v_passed is True:
                # Rule D: COMPLETED + exit_code == 0 + VERIFICATION_COMPLETED(passed=True) -> KNOWN_SUCCESS
                return CertaintyState.KNOWN_SUCCESS
            elif v_passed is False:
                return CertaintyState.CONFLICTING_PHYSICAL_STATE
            else:
                # Rule C: COMPLETED without VERIFICATION_COMPLETED -> UNKNOWN_PHYSICAL_STATE
                # Do NOT interpret exit_code == 0 or OBSERVATION_RECORDED as verified success!
                return CertaintyState.UNKNOWN_PHYSICAL_STATE

        # Rule F: EXECUTION_COMPLETED with exit_code != 0 (FAILED)
        if hist_status == "FAILED":
            if mutation_detected:
                # Process failed, but workspace partially modified -> CONFLICTING_PHYSICAL_STATE
                return CertaintyState.CONFLICTING_PHYSICAL_STATE
            else:
                # Process outcome is KNOWN_FAILURE, but physical workspace state is UNKNOWN without verification
                return CertaintyState.UNKNOWN_PHYSICAL_STATE

        # Rule G: KNOWN_NO_EFFECT
        # ToolDefinition metadata != physical evidence.
        # Do NOT produce KNOWN_NO_EFFECT from baseline_unchanged + ToolDefinition metadata alone.
        return CertaintyState.UNKNOWN_PHYSICAL_STATE
