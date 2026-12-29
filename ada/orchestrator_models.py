"""
Structured Orchestrator Result Models and Formatting Helpers (AD-23.2 / Block 5.5).

Extracted from `ada/orchestrator.py` without changing any public contract or behavior.
Re-exported from `ada.orchestrator` for 100% backward compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from ada.core.models import RecoveryAction
from ada.domain.goal import GoalEvaluationResult
from ada.planning.models import PlanState, PlanStepState, StructuredPlan
from ada.verification.engine import VerificationResult


@dataclass
class StepExecutionResult:
    step_id: str
    status: PlanStepState
    agent_output: str = ""
    verification_result: Optional[VerificationResult] = None
    error: Optional[str] = None


@dataclass
class OrchestratorResult:
    success: bool
    status: PlanState
    summary: str
    executed_plan: StructuredPlan
    step_results: Dict[str, StepExecutionResult]
    revisions_count: int
    cancellation_reason: Optional[str] = None
    goal_evaluation: Optional[GoalEvaluationResult] = None


@dataclass
class RecoveryDispatchResult:
    """
    Structured outcome of the Orchestrator Recovery Gateway dispatch.
    Represents conceptual resolution and routing of a RecoveryDecisionProposal.
    """
    success: bool
    action: Optional[RecoveryAction]
    handler: str
    status: str
    rationale: str
    metadata: Dict[str, Any] = field(default_factory=dict)


def format_orchestrator_result(result: OrchestratorResult) -> str:
    """Formats OrchestratorResult cleanly for CLI output."""
    lines = []
    if result.status == PlanState.CANCELLED:
        status_str = f"CANCELADO ({result.cancellation_reason or 'Aprobación no otorgada'})"
    else:
        status_str = "ÉXITO" if result.success else f"FALLÓ ({result.status.value})"
    lines.append("=== TAREA PLANIFICADA DETALLE DE EJECUCIÓN ===")
    lines.append(f"Estado final: {status_str}")
    if result.revisions_count > 0:
        lines.append(f"Replanificaciones realizadas: {result.revisions_count}")

    lines.append("\nPasos ejecutados:")
    for step in result.executed_plan.steps:
        st_res = result.step_results.get(step.id)
        st_status = step.status.value
        lines.append(f" - [{step.id}] {step.objective} -> Status: {st_status}")
        if st_res and st_res.agent_output:
            out_preview = st_res.agent_output.strip()
            if len(out_preview) > 300:
                out_preview = out_preview[:300] + "..."
            lines.append(f"   Resultado del agente: {out_preview}")
        if st_res and st_res.verification_result and not st_res.verification_result.passed:
            lines.append(f"   Verificación fallida: {st_res.verification_result.summary}")
    lines.append(f"\nResumen: {result.summary}")
    if result.goal_evaluation is not None:
        ge = result.goal_evaluation
        rec = ge.recommended_action.value if ge.recommended_action else "NONE"
        lines.append(f"Evaluación del objetivo: {ge.status.value} (acción recomendada: {rec})")
        if ge.rationale:
            lines.append(f"Detalle evaluación: {ge.rationale}")
    return "\n".join(lines)
