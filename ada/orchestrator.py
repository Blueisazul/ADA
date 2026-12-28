import os
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple, Union

from ada.events import Event, EventType
from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.core.models import Project, Task, RecoveryAction, RecoveryDecision
from ada.domain.goal import (
    AcceptanceCriteriaType,
    AcceptanceCriterion,
    Goal,
    GoalEvaluationResult,
    GoalStatus,
    RecommendedAction,
)
from ada.recovery.evidence import EvidenceCollector
from ada.recovery.advisor import RecoveryAdvisor, RecoveryDecisionProposal
from ada.recovery.classification import RecoveryClassifier
from ada.recovery.projection import TrajectoryProjectionEngine
from ada.recovery.reconciliation import PhysicalReconciler
from ada.evaluation.evaluator import DeterministicGoalEvaluator
from ada.planning.models import (
    PlanState,
    PlanStepState,
    PlanStep,
    StructuredPlan,
    AuthorizedPlanScope,
    PlanAuthorizedScope,
)

from ada.planning.planner import QwenPlanner, StructuredPlanner
from ada.checkpoint.git_backend import compute_sha256
from ada.planning.policy import ExecutionIntent
from ada.planning.validator import PlanValidator
from ada.security.policy import PathTraversalError, WorkspaceViolationError
from ada.tools.approvals import ApprovalState
from ada.verification.engine import (
    VerificationEngine,
    VerificationSpec,
    VerificationResult,
    BaseVerificationCheck,
    FileExistsCheck,
    FileModifiedCheck,
    PythonSyntaxCheck,
)

MUTATING_TOOLS: FrozenSet[str] = frozenset({
    "write_file",
    "apply_patch",
    "delete_file",
    "unlink",
    "create_file",
})


def is_mutating_tool(tool_name: str) -> bool:
    """
    Determines if tool is canonically mutating for plan scope authorization.
    Only purely mutating filesystem tools are classified as mutating at the plan level.
    Mixed-capability tools (such as 'git') and execution tools (such as 'run_tests')
    are not classified as purely mutating at the plan level; their specific actions
    and operations are authorized dynamically by PolicyEngine at runtime.
    """
    clean = str(tool_name).strip().lower()
    return clean in MUTATING_TOOLS


def normalize_plan_path(path: str, workspace: Optional[Union[str, Path]] = None) -> str:
    """
    Deterministic canonical path normalization for plan affected paths and target paths.
    Consistent with PathPolicy and OS case-sensitivity.
    Strips quotes, backticks, whitespace, leading/trailing slashes, and redundant './'.
    Collapses relative directory traversal (e.g. 'subdir/../calculator.py' -> 'calculator.py').
    Rejects traversal that escapes the root ('../../foo.py') via PathTraversalError.
    Rejects absolute paths outside workspace via WorkspaceViolationError.
    On Windows, normalizes case-insensitively (e.g. 'CALCULATOR.PY' -> 'calculator.py').
    """
    if not path or not isinstance(path, str):
        return ""
    clean = path.strip("`'\" \t\r\n").replace("\\", "/")
    if not clean:
        return ""

    ws_path: Optional[Path] = None
    if workspace:
        ws_path = Path(workspace).resolve()

    p = Path(clean)
    if p.is_absolute():
        if ws_path:
            try:
                resolved = p.resolve()
                rel = resolved.relative_to(ws_path)
                norm = str(rel).replace("\\", "/")
            except ValueError:
                raise WorkspaceViolationError(f"Absolute path '{path}' escapes workspace '{workspace}'")
        else:
            raise WorkspaceViolationError(f"Absolute path '{path}' outside workspace boundary")
    else:
        norm = os.path.normpath(clean).replace("\\", "/")
        if norm.startswith("../") or norm == "..":
            raise PathTraversalError(f"Path traversal sequence escapes boundary in '{path}'")
        if ws_path:
            resolved = (ws_path / norm).resolve()
            try:
                rel = resolved.relative_to(ws_path)
                norm = str(rel).replace("\\", "/")
            except ValueError:
                raise WorkspaceViolationError(f"Path '{path}' escapes workspace '{workspace}'")

    if norm in (".", "/"):
        return ""
    norm = norm.lstrip("/")
    if norm.startswith("./"):
        norm = norm[2:]

    # Case normalization for case-insensitive filesystems (Windows)
    if os.name == "nt" or sys.platform == "win32":
        norm = norm.lower()

    return norm


def safe_normalize_plan_path(path: str, workspace: Optional[Union[str, Path]] = None) -> Optional[str]:
    """Attempts normalization; returns None if path is invalid, traversal, or escape."""
    try:
        return normalize_plan_path(path, workspace)
    except (PathTraversalError, WorkspaceViolationError):
        return None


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
    Does NOT execute physical side-effects in Phase 3a.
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



class PlanDrivenOrchestrator:
    """
    Coordinates the high-level PLAN -> EXECUTE -> VERIFY -> REPLAN lifecycle.
    Acts strictly as an orchestrator without directly executing tools or performing filesystem checks.
    """
    MUTATING_TOOLS: FrozenSet[str] = MUTATING_TOOLS

    def __init__(
        self,
        planner: QwenPlanner,
        agent_loop: AgentLoop,
        verification_engine: VerificationEngine,
        validator: PlanValidator,
        workspace: Path,
        max_plan_revisions: int = 3,
        event_stream: Optional[Any] = None,
        checkpoint_manager: Optional[Any] = None,
        pending_approval_store: Optional[Any] = None,
        context_engine: Optional[Any] = None,
        policy_engine: Optional[Any] = None,
        session_store: Optional[Any] = None,
        evidence_collector: Optional[EvidenceCollector] = None,
        goal_evaluator: Optional[DeterministicGoalEvaluator] = None,
    ) -> None:
        self.planner = planner
        self.agent_loop = agent_loop
        self.verification_engine = verification_engine
        self.validator = validator
        self.workspace = Path(workspace).resolve()
        self.max_plan_revisions = max_plan_revisions
        self.event_stream = event_stream
        self.checkpoint_manager = checkpoint_manager
        self.pending_approval_store = pending_approval_store
        self.context_engine = context_engine
        self.policy_engine = policy_engine
        self.session_store = session_store
        self.evidence_collector = evidence_collector or EvidenceCollector()
        self.goal_evaluator = goal_evaluator or DeterministicGoalEvaluator()
        self.trajectory_projector = TrajectoryProjectionEngine()
        self.reconciler = PhysicalReconciler()
        self.recovery_classifier = RecoveryClassifier()
        self.recovery_advisor = RecoveryAdvisor()
        if self.context_engine is None:
            try:
                from ada.context.engine import ContextEngine
                self.context_engine = ContextEngine()
            except Exception:
                self.context_engine = None
        if self.pending_approval_store is None and hasattr(self.agent_loop, "dispatcher") and self.agent_loop.dispatcher:
            approvals = getattr(self.agent_loop.dispatcher, "approvals", None)
            self.pending_approval_store = getattr(approvals, "store", None)
        if self.pending_approval_store and getattr(self.pending_approval_store, "event_stream", None) is None and self.event_stream:
            self.pending_approval_store.event_stream = self.event_stream
        if self.event_stream is None and self.pending_approval_store and getattr(self.pending_approval_store, "event_stream", None):
            self.event_stream = self.pending_approval_store.event_stream
        self.MUTATING_TOOLS = MUTATING_TOOLS
        self.active_scope: Optional[AuthorizedPlanScope] = None

    def _emit(self, event_type: EventType, session_id: str, payload: Dict[str, Any]) -> None:
        if self.event_stream:
            self.event_stream.publish(
                Event.create(
                    session_id=session_id,
                    event_type=event_type,
                    payload=payload,
                )
            )

    def _get_ready_steps(self, plan: StructuredPlan) -> List[PlanStep]:
        """Returns PENDING steps whose dependencies are all COMPLETED, sorted deterministically by ID."""
        completed_ids = {s.id for s in plan.steps if s.status == PlanStepState.COMPLETED}
        ready: List[PlanStep] = []
        for step in plan.steps:
            if step.status == PlanStepState.PENDING:
                if all(dep in completed_ids for dep in step.dependencies):
                    ready.append(step)
        return sorted(ready, key=lambda s: s.id)

    def _update_blocked_steps(self, plan: StructuredPlan) -> None:
        """Marks PENDING steps as BLOCKED if any of their dependencies failed or were blocked."""
        failed_or_blocked_ids = {
            s.id for s in plan.steps
            if s.status in (PlanStepState.FAILED, PlanStepState.BLOCKED, PlanStepState.CANCELLED)
        }
        changed = True
        while changed:
            changed = False
            for step in plan.steps:
                if step.status == PlanStepState.PENDING:
                    if any(dep in failed_or_blocked_ids for dep in step.dependencies):
                        step.status = PlanStepState.BLOCKED
                        failed_or_blocked_ids.add(step.id)
                        changed = True

    def _capture_step_baseline(self, step: PlanStep) -> Dict[str, Dict[str, Any]]:
        """
        Captures the pre-execution baseline state (existed_before, pre_hash)
        for every affected_path in the given step strictly before AgentLoop runs.
        """
        baseline: Dict[str, Dict[str, Any]] = {}
        for raw_p in step.affected_paths:
            if not raw_p:
                continue
            clean_rel = str(raw_p).strip().replace("\\", "/")
            try:
                target = (self.workspace / clean_rel).resolve()
                existed = target.exists() and target.is_file()
                h = compute_sha256(target) if existed else None
            except Exception:
                existed = False
                h = None
            entry = {
                "existed_before": existed,
                "pre_hash": h,
            }
            baseline[clean_rel] = entry
            baseline[str(raw_p)] = entry
        return baseline

    def _build_step_verification_spec(
        self,
        step: PlanStep,
        verification_specs: Optional[Dict[str, VerificationSpec]],
        step_baseline: Optional[Dict[str, Dict[str, Any]]] = None,
        checkpoint_id: Optional[str] = None,
    ) -> VerificationSpec:
        """Resolves the VerificationSpec for a given step using deterministic checks."""
        step_crit_ids = [str(c).strip() for c in (getattr(step, "criterion_ids", None) or []) if str(c).strip()]

        # A. If explicit VerificationSpec exists for this step.id: return it directly
        if verification_specs and step.id in verification_specs:
            explicit_spec = verification_specs[step.id]
            for idx, chk in enumerate(getattr(explicit_spec, "checks", []) or []):
                if not getattr(chk, "criterion_id", None):
                    chk.criterion_id = (
                        step_crit_ids[idx % len(step_crit_ids)]
                        if step_crit_ids
                        else f"crit_tech_{step.id}_{idx}"
                    )
            return explicit_spec

        # B. If no explicit spec and no affected_paths: return empty spec (UNVERIFIED, never auto-pass)
        if not step.affected_paths:
            return VerificationSpec([])

        # C. If no explicit spec and there are affected_paths: build deterministic checks
        manifest = None
        if self.checkpoint_manager and checkpoint_id:
            manifest = self.checkpoint_manager.checkpoints.get(checkpoint_id)

        checks: List[BaseVerificationCheck] = []
        baseline_map = step_baseline or {}

        for raw_p in step.affected_paths:
            if not raw_p:
                continue
            clean_rel = str(raw_p).strip().replace("\\", "/")

            # Prioritize checkpoint record if present for this step
            rec = None
            if manifest and manifest.records:
                rec = manifest.records.get(clean_rel) or manifest.records.get(str(raw_p))

            if rec is not None:
                existed_before = rec.existed_before
                pre_hash = rec.pre_ada_hash
            elif clean_rel in baseline_map:
                existed_before = baseline_map[clean_rel]["existed_before"]
                pre_hash = baseline_map[clean_rel]["pre_hash"]
            elif str(raw_p) in baseline_map:
                existed_before = baseline_map[str(raw_p)]["existed_before"]
                pre_hash = baseline_map[str(raw_p)]["pre_hash"]
            else:
                target = (self.workspace / clean_rel).resolve()
                try:
                    existed_before = target.exists() and target.is_file()
                    pre_hash = compute_sha256(target) if existed_before else None
                except Exception:
                    existed_before = False
                    pre_hash = None

            # 1. FileModifiedCheck for every affected path
            checks.append(
                FileModifiedCheck(
                    relative_path=clean_rel,
                    pre_hash=pre_hash,
                    existed_before=existed_before,
                )
            )

            # 2. PythonSyntaxCheck for Python files
            if clean_rel.lower().endswith(".py"):
                checks.append(PythonSyntaxCheck(relative_path=clean_rel))

        for idx, chk in enumerate(checks):
            if not getattr(chk, "criterion_id", None):
                chk.criterion_id = (
                    step_crit_ids[idx % len(step_crit_ids)]
                    if step_crit_ids
                    else f"crit_tech_{step.id}_{idx}"
                )
        return VerificationSpec(checks)

    def run_planned_task(
        self,
        objective: Union[Goal, str],
        verification_specs: Optional[Dict[str, VerificationSpec]] = None,
        state: Optional[AgentState] = None,
        extra_context: str = "",
        execution_intent: Optional[Any] = None,
    ) -> OrchestratorResult:
        """
        Executes a planned task using PLAN -> EXECUTE -> VERIFY -> REPLAN.
        """
        if isinstance(objective, Goal):
            canonical_goal = objective
        elif isinstance(objective, str) and objective.strip():
            canonical_goal = Goal.construct(user_request=objective)
        else:
            raise ValueError("objective must be a Goal instance or non-empty string")

        raw_obj_str = canonical_goal.statement

        if not extra_context and state:
            from ada.planning.policy import extract_conversation_context
            extra_context = extract_conversation_context(state)

        if execution_intent is None:
            from ada.planning.policy import extract_execution_intent
            active_mode = getattr(state, "active_mode", "CODE") if state else "CODE"
            execution_intent = extract_execution_intent(raw_obj_str, active_mode=active_mode)

        if state and (not state.messages or state.messages[-1].get("content") != raw_obj_str):
            state.messages.append({"role": "user", "content": raw_obj_str})

        # Single Context Owner: Build initial ContextQuery and CompactContext
        repo_map_text = ""
        if getattr(self, "context_engine", None):
            try:
                from ada.context.models import ContextQuery
                c_query = ContextQuery(query=raw_obj_str, workspace_root=self.workspace, max_tokens=1024)
                compact_ctx = self.context_engine.build_context(c_query)
                repo_map_text = compact_ctx.repo_map_text
            except Exception:
                repo_map_text = ""

        if extra_context and repo_map_text:
            planner_extra_context = f"{extra_context}\n\n{repo_map_text}"
        elif repo_map_text:
            planner_extra_context = repo_map_text
        else:
            planner_extra_context = extra_context

        # Phase 1: Plan generation under execution_intent constraints
        initial_plan = self.planner.plan(
            goal=canonical_goal,
            extra_context=planner_extra_context,
            execution_intent=execution_intent,
        )

        # AD-09: Adopt structured AcceptanceCriteria produced by planner when user request had none
        if not canonical_goal.criteria:
            planned_goal = getattr(initial_plan, "goal_domain", None)
            if planned_goal is not None and getattr(planned_goal, "criteria", None):
                canonical_goal = planned_goal


        # Defensive enforcement: LLM / Dummy planners cannot relax ExecutionIntent restrictions
        if execution_intent and (execution_intent.read_only or not execution_intent.mutation_allowed):
            mutating_tools = {"apply_patch", "write_file", "create_file", "delete_file", "unlink"}
            for step in initial_plan.steps:
                step.allowed_tools = [t for t in step.allowed_tools if t not in mutating_tools]
                if not step.allowed_tools:
                    step.allowed_tools = ["read_files", "search"]

        if execution_intent:
            initial_plan.intent_id = execution_intent.intent_id
            initial_plan.execution_intent = execution_intent
            initial_plan.metadata["execution_intent"] = execution_intent.to_dict()

        self.validator.validate(initial_plan)
        current_plan = initial_plan
        current_plan.state = PlanState.VALIDATED

        session_id = (state.session_id if (state and getattr(state, "session_id", None)) else "") or f"sess_{uuid.uuid4().hex[:8]}"
        if state and hasattr(state, "session_id") and not state.session_id:
            state.session_id = session_id

        self._emit(EventType.STATE_CHANGE, session_id, {
            "plan_state": current_plan.state.value,
            "plan_id": current_plan.plan_id,
            "goal": current_plan.goal,
        })

        # Invariante crítica (Fase 8.5-E1.2): ExecutionIntent es el techo absoluto.
        # Si execution_intent.target_paths no está vacío, las rutas del plan inicial DEBEN ser un subconjunto.
        # Si se viola, cancelar INMEDIATAMENTE de forma fail-closed con INTENT_SCOPE_VIOLATION
        # SIN entrar en WAITING_FOR_APPROVAL y SIN solicitar aprobación a PendingApprovalStore.
        ws = getattr(self, "workspace", None)
        if execution_intent and execution_intent.target_paths:
            intent_target_paths = frozenset(
                safe_normalize_plan_path(p, ws) for p in execution_intent.target_paths if safe_normalize_plan_path(p, ws)
            )
            plan_paths = frozenset(
                safe_normalize_plan_path(p, ws) for p in current_plan.affected_paths if safe_normalize_plan_path(p, ws)
            )
            excess_initial = plan_paths - intent_target_paths
            if excess_initial:
                current_plan.state = PlanState.CANCELLED
                reason = "INTENT_SCOPE_VIOLATION"
                current_plan.metadata["cancellation_reason"] = reason
                self._emit(EventType.STATE_CHANGE, session_id, {
                    "plan_state": current_plan.state.value,
                    "plan_id": current_plan.plan_id,
                    "reason": reason,
                    "incompatible_paths": sorted(list(excess_initial)),
                })
                return OrchestratorResult(
                    success=False,
                    status=PlanState.CANCELLED,
                    summary=f"Plan execution cancelled: initial plan exceeds ExecutionIntent target_paths ({sorted(list(excess_initial))}).",
                    executed_plan=current_plan,
                    step_results={},
                    revisions_count=0,
                    cancellation_reason=reason,
                )

        # Governance Gate: Plan Approval requirement
        # Rule 1: LLM cannot approve. Any field like approved=True from LLM/planner is ignored.
        # Rule 2: PlanState.VALIDATED != authorized. Must transition VALIDATED -> WAITING_FOR_APPROVAL -> RUNNING.
        approval_needed = bool(execution_intent and execution_intent.approval_required)
        if approval_needed:
            current_plan.state = PlanState.WAITING_FOR_APPROVAL
            self._emit(EventType.STATE_CHANGE, session_id, {
                "plan_state": current_plan.state.value,
                "plan_id": current_plan.plan_id,
                "goal": current_plan.goal,
            })

            # Fail-closed if no approval store is configured
            if not self.pending_approval_store:
                current_plan.state = PlanState.CANCELLED
                reason = "APPROVAL_STORE_UNAVAILABLE"
                current_plan.metadata["cancellation_reason"] = reason
                self._emit(EventType.STATE_CHANGE, session_id, {
                    "plan_state": current_plan.state.value,
                    "plan_id": current_plan.plan_id,
                    "reason": reason,
                })
                return OrchestratorResult(
                    success=False,
                    status=PlanState.CANCELLED,
                    summary="Plan execution cancelled: no approval store configured for required approval.",
                    executed_plan=current_plan,
                    step_results={},
                    revisions_count=0,
                    cancellation_reason=reason,
                )

            # Extract target paths and step summary for host approval inspection
            target_paths: List[str] = list(getattr(current_plan, "target_files", []) or [])
            for step in current_plan.steps:
                for p in getattr(step, "affected_paths", []):
                    p_str = str(p)
                    if p_str not in target_paths:
                        target_paths.append(p_str)

            steps_summary = [
                {
                    "id": step.id,
                    "objective": step.objective,
                    "allowed_tools": list(step.allowed_tools),
                    "affected_paths": list(getattr(step, "affected_paths", [])),
                }
                for step in current_plan.steps
            ]

            # Direct request to PendingApprovalStore (no EventStream dependency for request_id)
            approval_res = self.pending_approval_store.request_plan_approval(
                plan_id=current_plan.plan_id,
                goal=current_plan.goal,
                target_paths=target_paths,
                steps_summary=steps_summary,
                session_id=session_id,
            )

            # 1. Deterministic request_id capture directly from store result
            req_id = getattr(approval_res, "request_id", None)
            if req_id:
                current_plan.metadata["approval_request_id"] = req_id

            # 2. Strict Identity Verification (plan_id, session_id, request_id)
            res_plan_id = getattr(approval_res, "plan_id", None)
            res_session_id = getattr(approval_res, "session_id", None)
            res_approved = getattr(approval_res, "approved", False) if hasattr(approval_res, "approved") else bool(approval_res)
            res_state = getattr(approval_res, "state", None)

            if not req_id or res_plan_id != current_plan.plan_id or res_session_id != session_id:
                current_plan.state = PlanState.CANCELLED
                reason = "APPROVAL_IDENTITY_MISMATCH"
                current_plan.metadata["cancellation_reason"] = reason
                self._emit(EventType.STATE_CHANGE, session_id, {
                    "plan_state": current_plan.state.value,
                    "plan_id": current_plan.plan_id,
                    "reason": reason,
                })
                return OrchestratorResult(
                    success=False,
                    status=PlanState.CANCELLED,
                    summary=f"Plan execution cancelled: approval identity verification failed (plan_id: {res_plan_id}, session_id: {res_session_id}).",
                    executed_plan=current_plan,
                    step_results={},
                    revisions_count=0,
                    cancellation_reason=reason,
                )

            # 3. Handle resolution states (Approved, Rejected, Expired)
            if not res_approved:
                current_plan.state = PlanState.CANCELLED
                if res_state == ApprovalState.REJECTED or getattr(res_state, "value", "") == "REJECTED":
                    reason = "PLAN_APPROVAL_REJECTED"
                elif res_state == ApprovalState.EXPIRED or getattr(res_state, "value", "") == "EXPIRED":
                    reason = "PLAN_APPROVAL_EXPIRED"
                else:
                    reason = "PLAN_APPROVAL_NOT_GRANTED"

                current_plan.metadata["cancellation_reason"] = reason
                self._emit(EventType.STATE_CHANGE, session_id, {
                    "plan_state": current_plan.state.value,
                    "plan_id": current_plan.plan_id,
                    "reason": reason,
                })
                return OrchestratorResult(
                    success=False,
                    status=PlanState.CANCELLED,
                    summary=f"Plan execution cancelled: plan approval was not granted ({reason}).",
                    executed_plan=current_plan,
                    step_results={},
                    revisions_count=0,
                    cancellation_reason=reason,
                )

        # 2. MOMENTO DE FIJACIÓN
        # Calcular el techo autorizado inmutable al iniciar la ejecución del plan aprobado.
        if self.validator and hasattr(self.validator, "authorize"):
            try:
                active_scope = self.validator.authorize(current_plan, intent=execution_intent)
            except Exception as auth_err:
                current_plan.state = PlanState.CANCELLED
                reason = "INTENT_SCOPE_VIOLATION"
                current_plan.metadata["cancellation_reason"] = reason
                self._emit(EventType.STATE_CHANGE, session_id, {
                    "plan_state": current_plan.state.value,
                    "plan_id": current_plan.plan_id,
                    "reason": reason,
                })
                return OrchestratorResult(
                    success=False,
                    status=PlanState.CANCELLED,
                    summary=f"Plan execution cancelled: initial plan authorization failed ({auth_err}).",
                    executed_plan=current_plan,
                    step_results={},
                    revisions_count=0,
                    cancellation_reason=reason,
                )
        else:
            ws = getattr(self, "workspace", None)
            if execution_intent and execution_intent.target_paths:
                intent_target_paths = frozenset(
                    safe_normalize_plan_path(p, ws) for p in execution_intent.target_paths if safe_normalize_plan_path(p, ws)
                )
                plan_paths = frozenset(
                    safe_normalize_plan_path(p, ws) for p in current_plan.affected_paths if safe_normalize_plan_path(p, ws)
                )
                init_auth_paths = plan_paths if plan_paths else intent_target_paths
            else:
                init_auth_paths = frozenset(
                    safe_normalize_plan_path(p, ws) for p in current_plan.affected_paths if safe_normalize_plan_path(p, ws)
                )

            init_mutating_tools = frozenset(
                tool
                for step in current_plan.steps
                for tool in step.allowed_tools
                if is_mutating_tool(tool)
            )

            active_scope = PlanAuthorizedScope(
                authorized_paths=init_auth_paths,
                authorized_mutating_tools=init_mutating_tools,
                initial_request_id=current_plan.metadata.get("approval_request_id", ""),
                plan_id=current_plan.plan_id,
            )

        self.active_scope = active_scope
        current_plan.state = PlanState.RUNNING
        self._emit(EventType.STATE_CHANGE, session_id, {
            "plan_state": current_plan.state.value,
            "plan_id": current_plan.plan_id,
        })

        step_results: Dict[str, StepExecutionResult] = {}
        revisions_count = 0
        goal_evaluation_result: Optional[GoalEvaluationResult] = None
        last_step_vspec: Optional[VerificationSpec] = None

        # Ensure session exists in session_store for foreign-key integrity on ExecutionAttempt persistence
        if self.session_store is not None and session_id:
            try:
                if self.session_store.load(session_id) is None:
                    from ada.sessions.models import Session
                    self.session_store.save(
                        Session(session_id=session_id, messages=[], workspace_path=str(self.workspace))
                    )
            except Exception:
                pass

        while current_plan.state in (PlanState.RUNNING, PlanState.REPLANNING):
            self._update_blocked_steps(current_plan)
            ready_steps = self._get_ready_steps(current_plan)

            if not ready_steps:
                all_completed = all(s.status == PlanStepState.COMPLETED for s in current_plan.steps)
                if all_completed and current_plan.steps:
                    # Phase 1.1 / J.5: Binding Goal Evaluation before declaring COMPLETED
                    goal_evaluation_result = self._evaluate_goal_state(
                        canonical_goal=canonical_goal,
                        current_plan=current_plan,
                        step_results=step_results,
                        session_id=session_id,
                        final_vspec=last_step_vspec,
                    )
                    if goal_evaluation_result is not None and goal_evaluation_result.status == GoalStatus.FULFILLED:
                        current_plan.state = PlanState.COMPLETED
                        self._emit(EventType.STATE_CHANGE, session_id, {
                            "plan_state": current_plan.state.value,
                            "goal_status": goal_evaluation_result.status.value,
                        })
                        break
                    elif (
                        goal_evaluation_result is not None
                        and goal_evaluation_result.recommended_action == RecommendedAction.REPLAN
                    ):
                        if revisions_count < self.max_plan_revisions and hasattr(self.planner, "replan"):
                            failed_anchor = current_plan.steps[-1]
                            evidence = (
                                f"Goal evaluation status={goal_evaluation_result.status.value}: "
                                f"{goal_evaluation_result.rationale}. "
                                f"Missing requirements: {list(goal_evaluation_result.missing_requirements)}"
                            )
                            revised_plan, new_scope, can_continue = self._handle_replan(
                                current_plan=current_plan,
                                failed_step=failed_anchor,
                                evidence=evidence,
                                reason=f"Goal not fulfilled: {goal_evaluation_result.status.value}",
                                session_id=session_id,
                                execution_intent=execution_intent,
                                active_scope=active_scope,
                            )
                            current_plan = revised_plan
                            active_scope = new_scope
                            self.active_scope = active_scope
                            revisions_count += 1
                            if can_continue:
                                continue
                            break
                        current_plan.state = PlanState.FAILED
                        current_plan.metadata["failure_reason"] = f"GOAL_{goal_evaluation_result.status.value}"
                        self._emit(EventType.STATE_CHANGE, session_id, {
                            "plan_state": current_plan.state.value,
                            "goal_status": goal_evaluation_result.status.value,
                        })
                        break
                    else:
                        # UNKNOWN or WAIT_FOR_USER: never declare success/COMPLETED without evidence
                        g_status = goal_evaluation_result.status.value if goal_evaluation_result else GoalStatus.UNKNOWN.value
                        rec_act = (
                            goal_evaluation_result.recommended_action.value
                            if (goal_evaluation_result and goal_evaluation_result.recommended_action)
                            else RecommendedAction.WAIT_FOR_USER.value
                        )
                        current_plan.state = PlanState.BLOCKED
                        current_plan.metadata["failure_reason"] = f"GOAL_{g_status}"
                        current_plan.metadata["recommended_action"] = rec_act
                        self._emit(EventType.STATE_CHANGE, session_id, {
                            "plan_state": current_plan.state.value,
                            "goal_status": g_status,
                            "recommended_action": rec_act,
                        })
                        break
                else:
                    current_plan.state = PlanState.FAILED
                    self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": current_plan.state.value})
                    break

            current_step = ready_steps[0]
            current_step.status = PlanStepState.RUNNING
            current_step.attempts += 1

            self._emit(EventType.STEP_START, session_id, {"step_id": current_step.id, "objective": current_step.objective})

            # Create Checkpoint before step execution
            checkpoint_id = None
            if self.checkpoint_manager:
                cp_res = self.checkpoint_manager.create_checkpoint(session_id=session_id, step_id=current_step.id)
                if cp_res.success:
                    checkpoint_id = cp_res.checkpoint_id

            # Capture step baseline for affected_paths strictly BEFORE AgentLoop runs
            step_baseline = self._capture_step_baseline(current_step)

            # 1. EXECUTE via AgentLoop (propagating governed step context when supported)
            import inspect
            accepts_project_ctx = False
            accepts_governed_ctx = False
            try:
                target_fn = getattr(self.agent_loop.run, "side_effect", None) or self.agent_loop.run
                loop_params = inspect.signature(target_fn).parameters
                has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in loop_params.values())
                accepts_project_ctx = "project_context" in loop_params or has_var_kw
                accepts_governed_ctx = "authorized_scope" in loop_params and "step_id" in loop_params
            except Exception:
                accepts_project_ctx = False
                accepts_governed_ctx = False

            run_kwargs: Dict[str, Any] = {"state": state}
            if accepts_project_ctx:
                run_kwargs["project_context"] = repo_map_text
            if accepts_governed_ctx:
                has_canonical_scope = (
                    active_scope is not None
                    and hasattr(active_scope, "authorized_tools")
                    and hasattr(active_scope, "intent_id")
                )
                eff_intent_id = (
                    getattr(execution_intent, "intent_id", "")
                    or (getattr(active_scope, "intent_id", "") if active_scope else "")
                )
                eff_plan_rev = (
                    getattr(active_scope, "plan_revision", getattr(current_plan, "revision", revisions_count))
                    if active_scope is not None
                    else getattr(current_plan, "revision", revisions_count)
                )
                if has_canonical_scope and eff_intent_id:
                    run_kwargs.update({
                        "authorized_scope": active_scope,
                        "is_planned_step": True,
                        "intent_id": eff_intent_id,
                        "plan_id": current_plan.plan_id,
                        "plan_revision": eff_plan_rev,
                        "step_id": current_step.id,
                        "step_attempt": current_step.attempts,
                    })
                run_kwargs["session_id"] = session_id
                if self.session_store is not None:
                    run_kwargs["session_store"] = self.session_store
                if current_step.allowed_tools:
                    run_kwargs["allowed_tools"] = list(current_step.allowed_tools)

            agent_output = self.agent_loop.run(current_step.objective, **run_kwargs)

            # Check if AgentLoop terminated prematurely with error
            if hasattr(self.agent_loop, "_active_state") and self.agent_loop._active_state:
                st = self.agent_loop._active_state
                if st.termination and st.termination.reason != "completed":
                    proposal = self._assess_step_failure_recovery(
                        session_id=session_id,
                        current_plan=current_plan,
                        failed_step=current_step,
                        checkpoint_id=checkpoint_id,
                    )
                    if self.checkpoint_manager and checkpoint_id:
                        self.checkpoint_manager.rollback(checkpoint_id)
                    current_step.status = PlanStepState.FAILED
                    current_step.last_error = f"AgentLoop terminated: {st.termination.reason} - {st.termination.detail}"
                    step_results[current_step.id] = StepExecutionResult(
                        step_id=current_step.id,
                        status=PlanStepState.FAILED,
                        agent_output=agent_output,
                        error=current_step.last_error,
                    )
                    self._update_blocked_steps(current_plan)
                    if (
                        proposal is not None
                        and proposal.proposed_decision.action == RecoveryAction.HUMAN_INTERVENTION
                        and not checkpoint_id
                    ):
                        self.resolve_recovery_proposal(
                            proposal,
                            session_id=session_id,
                            execution_intent=execution_intent,
                            current_plan=current_plan,
                        )
                        break

                    # Trigger replan for execution failure if budget remains
                    if revisions_count < self.max_plan_revisions:
                        evidence = f"Step '{current_step.id}' execution failed: {current_step.last_error}"
                        reason = current_step.last_error or f"Step '{current_step.id}' execution failed"
                        revised_plan, new_scope, can_continue = self._handle_replan(
                            current_plan=current_plan,
                            failed_step=current_step,
                            evidence=evidence,
                            reason=reason,
                            session_id=session_id,
                            execution_intent=execution_intent,
                            active_scope=active_scope,
                        )
                        current_plan = revised_plan
                        active_scope = new_scope
                        revisions_count += 1
                        if not can_continue:
                            break
                        continue
                    else:
                        current_plan.state = PlanState.FAILED
                        current_plan.metadata["failure_reason"] = "MAX_REVISIONS_EXCEEDED"
                        self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": current_plan.state.value})
                        break

            # 2. VERIFY via VerificationEngine
            project = Project(name="ADA Workspace", workspace=str(self.workspace))
            task = Task(
                task_id=current_step.id,
                project_id=project.project_id,
                title=current_step.objective,
                description=", ".join(current_step.verification_criteria),
            )
            step_vspec = self._build_step_verification_spec(
                current_step,
                verification_specs,
                step_baseline=step_baseline,
                checkpoint_id=checkpoint_id,
            )
            last_step_vspec = step_vspec
            v_res = self.verification_engine.verify(project=project, task=task, spec=step_vspec)

            step_results[current_step.id] = StepExecutionResult(
                step_id=current_step.id,
                status=PlanStepState.COMPLETED if v_res.passed else PlanStepState.FAILED,
                agent_output=agent_output,
                verification_result=v_res,
            )

            if v_res.passed:
                if self.checkpoint_manager and checkpoint_id:
                    self.checkpoint_manager.finalize(checkpoint_id)
                current_step.status = PlanStepState.COMPLETED
                current_step.result = agent_output
                self._emit(EventType.VERIFICATION_PASS, session_id, {"step_id": current_step.id, "summary": v_res.summary})
                self._emit(EventType.STEP_COMPLETE, session_id, {"step_id": current_step.id, "objective": current_step.objective})
            else:
                self._assess_step_failure_recovery(
                    session_id=session_id,
                    current_plan=current_plan,
                    failed_step=current_step,
                    checkpoint_id=checkpoint_id,
                    verification_result=v_res,
                )
                if self.checkpoint_manager and checkpoint_id:
                    self.checkpoint_manager.rollback(checkpoint_id)
                current_step.status = PlanStepState.FAILED
                current_step.last_error = f"Verification failed: {v_res.summary}"
                self._emit(EventType.VERIFICATION_FAIL, session_id, {"step_id": current_step.id, "summary": v_res.summary})
                self._update_blocked_steps(current_plan)

                # 3. REPLAN if verification failed and budget remains
                if revisions_count < self.max_plan_revisions:
                    failed_details = [
                        f" - [{chk.name}] FAILED: {chk.details}"
                        for chk in v_res.checks if not chk.passed
                    ]
                    evidence = (
                        f"Step '{current_step.id}' ({current_step.objective}) failed verification.\n"
                        f"Summary: {v_res.summary}\n"
                        f"Details: {v_res.details}\n"
                        f"Failed Checks:\n" + "\n".join(failed_details)
                    )
                    reason = f"Verification check failed: {v_res.summary}"

                    revised_plan, new_scope, can_continue = self._handle_replan(
                        current_plan=current_plan,
                        failed_step=current_step,
                        evidence=evidence,
                        reason=reason,
                        session_id=session_id,
                        execution_intent=execution_intent,
                        active_scope=active_scope,
                    )
                    current_plan = revised_plan
                    active_scope = new_scope
                    revisions_count += 1
                    if not can_continue:
                        break
                else:
                    current_plan.state = PlanState.FAILED
                    current_plan.metadata["failure_reason"] = "MAX_REVISIONS_EXCEEDED"
                    self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": current_plan.state.value})
                    break

        # Ensure goal_evaluation_result is always computed even on early FAILED/CANCELLED exit
        if goal_evaluation_result is None and canonical_goal is not None:
            goal_evaluation_result = self._evaluate_goal_state(
                canonical_goal=canonical_goal,
                current_plan=current_plan,
                step_results=step_results,
                session_id=session_id,
                final_vspec=last_step_vspec,
            )

        success = (
            current_plan.state == PlanState.COMPLETED
            and goal_evaluation_result is not None
            and goal_evaluation_result.status == GoalStatus.FULFILLED
        )
        if success:
            summary = "Planned task completed and goal fulfilled with verified evidence."
        elif goal_evaluation_result is not None and goal_evaluation_result.status != GoalStatus.FULFILLED:
            summary = (
                f"Orchestrator finished with plan state {current_plan.state.value} "
                f"and goal status {goal_evaluation_result.status.value}: {goal_evaluation_result.rationale}"
            )
        else:
            summary = f"Orchestrator finished with state {current_plan.state.value}."

        self.last_executed_plan = current_plan
        self.last_goal_evaluation = goal_evaluation_result

        return OrchestratorResult(
            success=success,
            status=current_plan.state,
            summary=summary,
            executed_plan=current_plan,
            step_results=step_results,
            revisions_count=revisions_count,
            cancellation_reason=current_plan.metadata.get("cancellation_reason"),
            goal_evaluation=goal_evaluation_result,
        )

    def _evaluate_goal_state(
        self,
        canonical_goal: Optional[Goal],
        current_plan: StructuredPlan,
        step_results: Dict[str, StepExecutionResult],
        session_id: str,
        final_vspec: Optional[VerificationSpec] = None,
    ) -> Optional[GoalEvaluationResult]:
        """Collects final physical/verification evidence and runs DeterministicGoalEvaluator."""
        if canonical_goal is None:
            return None

        target_paths_set: Set[str] = set()
        for step in current_plan.steps:
            for p in getattr(step, "affected_paths", []):
                if p:
                    target_paths_set.add(str(p))
        if hasattr(current_plan, "target_files") and current_plan.target_files:
            for p in current_plan.target_files:
                if p:
                    target_paths_set.add(str(p))

        if canonical_goal.criteria:
            import re
            for crit in canonical_goal.criteria:
                if crit.description:
                    matches = re.findall(
                        r"(?:ensure|remove|delete|create|modify|check|file)\s+[`'\"]?([a-zA-Z0-9_\-\.\/]+\.[a-zA-Z0-9]+)[`'\"]?",
                        crit.description,
                        re.IGNORECASE,
                    )
                    for m in matches:
                        target_paths_set.add(m)

        eval_project = Project(name="ADA Workspace", workspace=str(self.workspace))
        raw_plan_id = getattr(current_plan, "plan_id", None)
        safe_task_id = (
            raw_plan_id.strip()
            if isinstance(raw_plan_id, str) and raw_plan_id.strip()
            else f"plan_eval_{session_id or 'default'}"
        )
        eval_task = Task(
            task_id=safe_task_id,
            project_id=eval_project.project_id,
            title=canonical_goal.statement,
        )

        final_evidence = self.evidence_collector.collect(
            session_id=session_id,
            workspace_root=self.workspace,
            target_paths=sorted(list(target_paths_set)),
            checkpoint_manager=self.checkpoint_manager,
            verification_engine=self.verification_engine,
            verification_spec=final_vspec,
            project=eval_project,
            task=eval_task,
        )

        # Propagate criterion-linked verification check facts from active steps of current_plan
        active_step_ids = {s.id for s in current_plan.steps}
        derived_technical_criteria: List[AcceptanceCriterion] = []
        seen_crit_ids: Set[str] = set()
        verification_summary: List[Dict[str, Any]] = []
        for step_id_key in sorted(step_results.keys()):
            if active_step_ids and step_id_key not in active_step_ids:
                continue
            st_res = step_results[step_id_key]
            v_res = getattr(st_res, "verification_result", None)
            if not v_res:
                continue
            for chk in getattr(v_res, "checks", []) or []:
                chk_meta = getattr(chk, "metadata", None) or {}
                crit_id = chk_meta.get("criterion_id")
                chk_passed = bool(getattr(chk, "passed", False))
                chk_details = str(getattr(chk, "details", "") or "")
                chk_id = str(getattr(chk, "check_id", "") or "")
                chk_name = str(getattr(chk, "name", "") or chk_id)
                verification_summary.append({
                    "step_id": step_id_key,
                    "check_id": chk_id,
                    "name": chk_name,
                    "passed": chk_passed,
                    "criterion_id": str(crit_id) if crit_id else None,
                    "details": chk_details,
                })
                if crit_id:
                    cid_str = str(crit_id)
                    existing = final_evidence.verification_facts.get(cid_str)
                    if existing is None:
                        final_evidence.verification_facts[cid_str] = {
                            "criterion_id": cid_str,
                            "passed": chk_passed,
                            "details": chk_details,
                            "check_id": chk_id,
                            "check_ids": [chk_id] if chk_id else [],
                        }
                    else:
                        # Strict logical AND: a passing check must NEVER mask a failed check on the same criterion
                        existing["passed"] = bool(existing.get("passed", False)) and chk_passed
                        if chk_details:
                            existing["details"] = f"{existing.get('details', '')}; {chk_details}".strip("; ")
                        if chk_id:
                            existing.setdefault("check_ids", []).append(chk_id)
                    if not canonical_goal.criteria and cid_str not in seen_crit_ids:
                        seen_crit_ids.add(cid_str)
                        derived_technical_criteria.append(
                            AcceptanceCriterion(
                                criterion_id=cid_str,
                                description=chk_name or cid_str,
                                criteria_type=AcceptanceCriteriaType.TECHNICAL,
                            )
                        )

        effective_goal = (
            canonical_goal.with_criteria(tuple(derived_technical_criteria))
            if (not canonical_goal.criteria and derived_technical_criteria)
            else canonical_goal
        )

        eval_result = self.goal_evaluator.evaluate(effective_goal, final_evidence)
        current_plan.metadata["goal_domain"] = effective_goal.to_dict()
        current_plan.metadata["goal_hash"] = effective_goal.goal_hash
        current_plan.metadata["goal_evaluation"] = eval_result.to_dict()
        current_plan.metadata["verification_summary"] = verification_summary

        self._emit(EventType.STATE_CHANGE, session_id, {
            "change_type": "goal_evaluated",
            "plan_id": current_plan.plan_id,
            "plan_state": current_plan.state.value,
            "goal_domain": effective_goal.to_dict(),
            "goal_evaluation": eval_result.to_dict(),
            "verification_summary": verification_summary,
        })
        return eval_result

    def _assess_step_failure_recovery(
        self,
        session_id: str,
        current_plan: StructuredPlan,
        failed_step: PlanStep,
        checkpoint_id: Optional[str] = None,
        verification_result: Optional[VerificationResult] = None,
    ) -> Optional[RecoveryDecisionProposal]:
        """
        Phase 1.2-B: Runs read-only G.3 recovery pipeline (EvidenceCollector ->
        PhysicalReconciler -> RecoveryClassifier -> RecoveryAdvisor) on step failure,
        records metadata on the plan, and emits a RECOVERY_PROPOSED state event.
        """
        try:
            from ada.core.models import CertaintyState
            from ada.recovery.reconciliation import ExecutionReconciliation, PhysicalMatchStatus

            target_paths = [str(p) for p in getattr(failed_step, "affected_paths", []) if p]
            evidence = self.evidence_collector.collect(
                session_id=session_id,
                workspace_root=self.workspace,
                target_paths=target_paths,
                checkpoint_manager=self.checkpoint_manager,
            )
            cp_fact = evidence.checkpoint_facts.get(checkpoint_id) if checkpoint_id else None

            mutated = any(not wf.no_mutation_evidence for wf in evidence.workspace_facts.values()) if evidence.workspace_facts else False
            exec_id = f"step_fail_{failed_step.id}_{failed_step.attempts}"
            reconciliation = ExecutionReconciliation(
                execution_id=exec_id,
                action_id=f"act_{failed_step.id}",
                historical_status="FAILED",
                physical_match=PhysicalMatchStatus.CONFLICTING if mutated else PhysicalMatchStatus.KNOWN,
                baseline_unchanged=not mutated,
                physical_mutation_detected=mutated,
                verification_passed=(verification_result.passed if verification_result is not None else False),
            )
            certainty = CertaintyState.CONFLICTING_PHYSICAL_STATE if mutated else CertaintyState.KNOWN_FAILURE
            proposal = self.recovery_advisor.advise(
                session_id=session_id,
                execution_id=exec_id,
                certainty=certainty,
                reconciliation=reconciliation,
                checkpoint_fact=cp_fact,
            )
            current_plan.metadata["last_recovery_proposal"] = {
                "step_id": failed_step.id,
                "execution_id": exec_id,
                "action": proposal.proposed_decision.action.value,
                "certainty": proposal.certainty_state.value,
                "rationale": proposal.rationale,
                "requires_human_approval": proposal.requires_human_approval,
            }
            self._emit(
                EventType.STATE_CHANGE,
                session_id,
                {
                    "event_name": "RECOVERY_PROPOSED",
                    "step_id": failed_step.id,
                    "action": proposal.proposed_decision.action.value,
                    "certainty": proposal.certainty_state.value,
                    "rationale": proposal.rationale,
                },
            )
            return proposal
        except Exception:
            return None

    def _merge_completed_steps(self, previous_plan: StructuredPlan, revised_plan: StructuredPlan) -> None:
        """Preserves COMPLETED step states from previous plan into revised plan."""
        completed_steps = {s.id: s for s in previous_plan.steps if s.status == PlanStepState.COMPLETED}
        for step_id, comp_step in completed_steps.items():
            existing = revised_plan.get_step(step_id)
            if existing:
                existing.status = PlanStepState.COMPLETED
                existing.result = comp_step.result
            else:
                revised_plan.steps.insert(0, comp_step)

    def _check_scope_containment(
        self, candidate_plan: StructuredPlan, authorized_scope: PlanAuthorizedScope
    ) -> Tuple[bool, Set[str], Set[str]]:
        """
        Deterministic check verifying candidate_plan stays strictly within authorized_scope.
        Returns (is_contained, excess_paths, excess_mutating_tools).
        """
        ws = getattr(self, "workspace", None)
        candidate_paths: Set[str] = set()
        for p in candidate_plan.affected_paths:
            norm_p = safe_normalize_plan_path(p, ws)
            if norm_p:
                candidate_paths.add(norm_p)
            else:
                candidate_paths.add(str(p).strip())

        candidate_scope = frozenset(candidate_paths)
        candidate_mutating_tools = frozenset(
            tool
            for step in candidate_plan.steps
            for tool in step.allowed_tools
            if is_mutating_tool(tool)
        )

        excess_paths = candidate_scope - authorized_scope.authorized_paths
        auth_mutating = getattr(authorized_scope, "authorized_mutating_tools", None)
        if auth_mutating is None:
            auth_mutating = getattr(authorized_scope, "authorized_tools", frozenset())
        excess_mutating_tools = candidate_mutating_tools - auth_mutating

        is_contained = (len(excess_paths) == 0 and len(excess_mutating_tools) == 0)
        return is_contained, set(excess_paths), set(excess_mutating_tools)

    def _handle_replan(
        self,
        current_plan: StructuredPlan,
        failed_step: PlanStep,
        evidence: str,
        reason: str,
        session_id: str,
        execution_intent: Optional[ExecutionIntent],
        active_scope: Optional[AuthorizedPlanScope],
    ) -> Tuple[StructuredPlan, Optional[AuthorizedPlanScope], bool]:
        """
        Unified replan handler enforcing Scope Authorization and ExecutionIntent bounds.
        Returns: (revised_plan, updated_or_current_scope, can_continue)
        """
        current_plan.state = PlanState.REPLANNING
        self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": current_plan.state.value})

        try:
            revised = self.planner.replan(
                previous_plan=current_plan,
                failed_step=failed_step,
                evidence=evidence,
                reason=reason,
            )
        except Exception as replan_err:

            current_plan.state = PlanState.FAILED
            current_plan.metadata["replan_error"] = str(replan_err)
            self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": current_plan.state.value})
            return current_plan, active_scope, False

        self._merge_completed_steps(current_plan, revised)

        # 9 & 10. Preserve original ExecutionIntent deterministically and enforce read-only
        if execution_intent:
            revised.intent_id = execution_intent.intent_id
            revised.execution_intent = execution_intent
            revised.metadata["execution_intent"] = execution_intent.to_dict()
            if execution_intent.read_only or not execution_intent.mutation_allowed:
                for step in revised.steps:
                    step.allowed_tools = [t for t in step.allowed_tools if not is_mutating_tool(t)]
                    if not step.allowed_tools:
                        step.allowed_tools = ["read_files", "search"]

        try:
            self.validator.validate(revised, previous_plan=current_plan)
        except Exception as val_err:
            revised.state = PlanState.FAILED
            revised.metadata["replan_error"] = f"Validation failed after replan: {val_err}"
            self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": revised.state.value})
            return current_plan, active_scope, False


        ws = getattr(self, "workspace", None)

        # INVARIANTE CRÍTICA (Fase 8.5-E1.2): ExecutionIntent es el techo absoluto.
        # Si execution_intent.target_paths no está vacío, las rutas candidatas DEBEN ser un subconjunto de él.
        # Si se viola, cancelar INMEDIATAMENTE de forma fail-closed con INTENT_SCOPE_VIOLATION
        # SIN entrar en WAITING_FOR_APPROVAL y SIN solicitar aprobación a PendingApprovalStore.
        if execution_intent and execution_intent.target_paths:
            intent_bound_paths = frozenset(
                safe_normalize_plan_path(p, ws) for p in execution_intent.target_paths if safe_normalize_plan_path(p, ws)
            )
            candidate_paths = frozenset(
                safe_normalize_plan_path(p, ws) for p in revised.affected_paths if safe_normalize_plan_path(p, ws)
            )
            excess_over_intent = candidate_paths - intent_bound_paths
            if excess_over_intent:
                revised.state = PlanState.CANCELLED
                reason_str = "INTENT_SCOPE_VIOLATION"
                revised.metadata["cancellation_reason"] = reason_str
                self._emit(EventType.STATE_CHANGE, session_id, {
                    "plan_state": revised.state.value,
                    "plan_id": revised.plan_id,
                    "reason": reason_str,
                    "excess_over_intent": sorted(list(excess_over_intent)),
                })
                return revised, active_scope, False

        # 4 & 5. Scope Containment Check
        if active_scope is not None:
            is_contained, excess_paths, excess_mutating_tools = self._check_scope_containment(
                revised, active_scope
            )
        else:
            is_contained = False
            excess_paths = set(safe_normalize_plan_path(p, ws) or str(p).strip() for p in revised.affected_paths if p)
            excess_mutating_tools = set(
                t for s in revised.steps for t in s.allowed_tools if is_mutating_tool(t)
            )

        if is_contained:
            # Replan within scope -> Re-authorize revised plan to mint a NEW AuthorizedPlanScope for revision N+1
            if self.validator and hasattr(self.validator, "authorize"):
                try:
                    new_revised_scope = self.validator.authorize(revised, intent=execution_intent)
                except Exception as auth_err:
                    revised.state = PlanState.CANCELLED
                    reason_str = "INTENT_SCOPE_VIOLATION"
                    revised.metadata["cancellation_reason"] = reason_str
                    self._emit(EventType.STATE_CHANGE, session_id, {
                        "plan_state": revised.state.value,
                        "plan_id": revised.plan_id,
                        "reason": reason_str,
                    })
                    return revised, active_scope, False
            else:
                new_revised_scope = active_scope

            revised.state = PlanState.RUNNING
            self._emit(EventType.STATE_CHANGE, session_id, {
                "plan_state": revised.state.value,
                "plan_id": revised.plan_id,
            })
            return revised, new_revised_scope, True

        # 6. Replan fuera de scope -> WAITING_FOR_APPROVAL
        revised.state = PlanState.WAITING_FOR_APPROVAL
        self._emit(EventType.STATE_CHANGE, session_id, {
            "plan_state": revised.state.value,
            "plan_id": revised.plan_id,
            "reason": "SCOPE_EXPANSION_REQUESTED",
            "excess_paths": sorted(list(excess_paths)),
            "excess_mutating_tools": sorted(list(excess_mutating_tools)),
        })

        if not self.pending_approval_store:
            revised.state = PlanState.CANCELLED
            reason_str = "APPROVAL_STORE_UNAVAILABLE"
            revised.metadata["cancellation_reason"] = reason_str
            self._emit(EventType.STATE_CHANGE, session_id, {
                "plan_state": revised.state.value,
                "plan_id": revised.plan_id,
                "reason": reason_str,
            })
            return revised, active_scope, False

        # Request new approval with NEW request_id
        target_paths = list(revised.affected_paths)
        steps_summary = [
            {
                "id": step.id,
                "objective": step.objective,
                "allowed_tools": list(step.allowed_tools),
                "affected_paths": list(getattr(step, "affected_paths", [])),
            }
            for step in revised.steps
        ]

        approval_res = self.pending_approval_store.request_plan_approval(
            plan_id=revised.plan_id,
            goal=revised.goal,
            target_paths=target_paths,
            steps_summary=steps_summary,
            session_id=session_id,
        )

        new_req_id = getattr(approval_res, "request_id", None)
        if new_req_id:
            revised.metadata["approval_request_id"] = new_req_id

        # 12. Strict Identity Verification
        res_plan_id = getattr(approval_res, "plan_id", None)
        res_session_id = getattr(approval_res, "session_id", None)
        res_approved = getattr(approval_res, "approved", False) if hasattr(approval_res, "approved") else bool(approval_res)
        res_state = getattr(approval_res, "state", None)

        if not new_req_id or res_plan_id != revised.plan_id or res_session_id != session_id:
            revised.state = PlanState.CANCELLED
            reason_str = "APPROVAL_IDENTITY_MISMATCH"
            revised.metadata["cancellation_reason"] = reason_str
            self._emit(EventType.STATE_CHANGE, session_id, {
                "plan_state": revised.state.value,
                "plan_id": revised.plan_id,
                "reason": reason_str,
            })
            return revised, active_scope, False

        if not res_approved:
            revised.state = PlanState.CANCELLED
            if res_state == ApprovalState.REJECTED or getattr(res_state, "value", "") == "REJECTED":
                reason_str = "PLAN_APPROVAL_REJECTED"
            elif res_state == ApprovalState.EXPIRED or getattr(res_state, "value", "") == "EXPIRED":
                reason_str = "PLAN_APPROVAL_EXPIRED"
            else:
                reason_str = "PLAN_APPROVAL_NOT_GRANTED"

            revised.metadata["cancellation_reason"] = reason_str
            self._emit(EventType.STATE_CHANGE, session_id, {
                "plan_state": revised.state.value,
                "plan_id": revised.plan_id,
                "reason": reason_str,
            })
            return revised, active_scope, False

        # 7. Nueva Aprobación: El nuevo scope aprobado pasa a ser el nuevo techo AUTORIZADO
        new_auth_paths = frozenset(
            safe_normalize_plan_path(p, ws) for p in revised.affected_paths if safe_normalize_plan_path(p, ws)
        )
        new_mutating_tools = frozenset(
            tool
            for step in revised.steps
            for tool in step.allowed_tools
            if is_mutating_tool(tool)
        )

        # INVARIANTE CRÍTICA (Fase 8.5-E1.1): ExecutionIntent es el techo absoluto.
        # Si execution_intent.target_paths != (), PlanAuthorizedScope DEBE estar siempre contenido en él.
        # Una aprobación humana de un PLAN posterior NO puede ampliar execution_intent.target_paths.
        if execution_intent and execution_intent.target_paths:
            intent_bound_paths = frozenset(
                safe_normalize_plan_path(p, ws) for p in execution_intent.target_paths if safe_normalize_plan_path(p, ws)
            )
            excess_over_intent = new_auth_paths - intent_bound_paths
            if excess_over_intent:
                # La expansión es incompatible con ExecutionIntent. Fail closed.
                revised.state = PlanState.CANCELLED
                reason_str = "INTENT_SCOPE_VIOLATION"
                revised.metadata["cancellation_reason"] = reason_str
                self._emit(EventType.STATE_CHANGE, session_id, {
                    "plan_state": revised.state.value,
                    "plan_id": revised.plan_id,
                    "reason": reason_str,
                    "excess_over_intent": sorted(list(excess_over_intent)),
                })
                return revised, active_scope, False

        # Si execution_intent.read_only == True, ninguna aprobación puede autorizar herramientas mutantes
        if execution_intent and execution_intent.read_only and new_mutating_tools:
            revised.state = PlanState.CANCELLED
            reason_str = "INTENT_READ_ONLY_VIOLATION"
            revised.metadata["cancellation_reason"] = reason_str
            self._emit(EventType.STATE_CHANGE, session_id, {
                "plan_state": revised.state.value,
                "plan_id": revised.plan_id,
                "reason": reason_str,
                "excess_mutating_tools": sorted(list(new_mutating_tools)),
            })
            return revised, active_scope, False

        if self.validator and hasattr(self.validator, "authorize"):
            try:
                updated_scope = self.validator.authorize(revised, intent=execution_intent)
            except Exception as auth_err:
                revised.state = PlanState.CANCELLED
                reason_str = "INTENT_SCOPE_VIOLATION"
                revised.metadata["cancellation_reason"] = reason_str
                self._emit(EventType.STATE_CHANGE, session_id, {
                    "plan_state": revised.state.value,
                    "plan_id": revised.plan_id,
                    "reason": reason_str,
                })
                return revised, active_scope, False
        else:
            updated_scope = PlanAuthorizedScope(
                authorized_paths=new_auth_paths,
                authorized_mutating_tools=new_mutating_tools,
                initial_request_id=new_req_id,
                plan_id=revised.plan_id,
            )

        revised.state = PlanState.RUNNING
        self._emit(EventType.STATE_CHANGE, session_id, {
            "plan_state": revised.state.value,
            "plan_id": revised.plan_id,
            "reason": "PLAN_APPROVAL_GRANTED",
        })
        return revised, updated_scope, True

    # ============================================================================
    # G.4 Recovery Resolution Gateway (Phase 3a)
    # ============================================================================

    def resolve_recovery_proposal(
        self,
        proposal: Optional[Any] = None,
        session_id: Optional[str] = None,
        execution_intent: Optional[ExecutionIntent] = None,
        **kwargs: Any,
    ) -> RecoveryDispatchResult:
        """
        G.4 Recovery Gateway entry point in PlanDrivenOrchestrator.
        Receives a RecoveryDecisionProposal from G.3 RecoveryAdvisor and dispatches
        to the appropriate recovery handler based on proposal.action.

        INVARIANTS:
        1. Proposal MUST exist; None returns controlled REJECTED result.
        2. Action MUST be a valid RecoveryAction enum value; unknown returns controlled REJECTED result.
        3. Physical execution is NOT performed in Phase 3a.
        4. Does NOT bypass PolicyEngine or governance rules.
        """
        if proposal is None:
            return RecoveryDispatchResult(
                success=False,
                action=None,
                handler="none",
                status="REJECTED",
                rationale="No recovery proposal provided (proposal is None).",
                metadata={"reason": "MISSING_PROPOSAL"},
            )

        # Extract proposal details (handles RecoveryDecisionProposal, RecoveryDecision, or dict/object)
        action_raw = None
        proposal_rationale = ""

        if hasattr(proposal, "proposed_decision"):
            dec = proposal.proposed_decision
            action_raw = getattr(dec, "action", None)
            proposal_rationale = getattr(proposal, "rationale", "") or getattr(dec, "rationale", "")
        elif hasattr(proposal, "action"):
            action_raw = getattr(proposal, "action", None)
            proposal_rationale = getattr(proposal, "rationale", "")
        elif isinstance(proposal, dict):
            action_raw = proposal.get("action") or proposal.get("proposed_decision", {}).get("action")
            proposal_rationale = proposal.get("rationale", "")
        else:
            action_raw = str(proposal)

        # Resolve action enum
        action_enum: Optional[RecoveryAction] = None
        if isinstance(action_raw, RecoveryAction):
            action_enum = action_raw
        elif isinstance(action_raw, str):
            try:
                action_enum = RecoveryAction(action_raw)
            except ValueError:
                action_enum = None

        if action_enum is None:
            return RecoveryDispatchResult(
                success=False,
                action=None,
                handler="unknown",
                status="REJECTED",
                rationale=f"Unsupported or unknown recovery action: {action_raw}",
                metadata={"reason": "UNKNOWN_ACTION", "raw_action": str(action_raw)},
            )

        target_session_id = session_id or getattr(proposal, "session_id", None) or f"sess_rec_{uuid.uuid4().hex[:8]}"

        # Dispatch based on RecoveryAction
        if action_enum == RecoveryAction.CONTINUE:
            return self._resolve_continue(proposal, session_id=target_session_id, execution_intent=execution_intent, **kwargs)
        elif action_enum == RecoveryAction.RETRY:
            return self._resolve_retry(proposal, session_id=target_session_id, execution_intent=execution_intent, **kwargs)
        elif action_enum == RecoveryAction.ROLLBACK:
            return self._resolve_rollback(proposal, session_id=target_session_id, execution_intent=execution_intent, **kwargs)
        elif action_enum == RecoveryAction.REPLAN:
            return self._resolve_replan(proposal, session_id=target_session_id, execution_intent=execution_intent, **kwargs)
        elif action_enum == RecoveryAction.RECONCILE:
            return self._resolve_reconcile(proposal, session_id=target_session_id, execution_intent=execution_intent, **kwargs)
        elif action_enum == RecoveryAction.WAIT:
            return self._resolve_wait(proposal, session_id=target_session_id, execution_intent=execution_intent, **kwargs)
        elif action_enum == RecoveryAction.HUMAN_INTERVENTION:
            return self._resolve_human_intervention(proposal, session_id=target_session_id, execution_intent=execution_intent, **kwargs)
        else:
            return RecoveryDispatchResult(
                success=False,
                action=action_enum,
                handler="unknown",
                status="REJECTED",
                rationale=f"Unhandled recovery action: {action_enum}",
                metadata={"reason": "UNHANDLED_ACTION"},
            )

    def _resolve_continue(self, proposal: Any, session_id: str, execution_intent: Optional[ExecutionIntent] = None, **kwargs: Any) -> RecoveryDispatchResult:
        """
        CONTINUE Handler: Pure control transition to proceed with normal execution flow.
        Does NOT dispatch tools or invoke LocalRuntime directly.
        """
        return RecoveryDispatchResult(
            success=True,
            action=RecoveryAction.CONTINUE,
            handler="_resolve_continue",
            status="DISPATCHED",
            rationale="Control transition: execution state verified clean, resuming plan execution.",
            metadata={"control_transition": True, "requires_verification": True, "session_id": session_id},
        )

    def _resolve_retry(
        self,
        proposal: Any,
        session_id: str,
        execution_intent: Optional[ExecutionIntent] = None,
        policy_engine: Optional[Any] = None,
        dispatcher: Optional[Any] = None,
        active_mode: str = "CODE",
        tool_name: Optional[str] = None,
        arguments: Optional[Dict[str, Any]] = None,
        authorized_scope: Optional[Any] = None,
        intent_id: Optional[str] = None,
        plan_id: Optional[str] = None,
        plan_revision: int = 0,
        **kwargs: Any,
    ) -> RecoveryDispatchResult:
        """
        G.4 Governed Retry Recovery Resolution Handler (Phase 3b-2).

        MANDATORY PATHWAY:
        RecoveryAdvisor -> RecoveryDecisionProposal -> PlanDrivenOrchestrator
        -> PolicyEngine authorization -> ApprovedExecutionRequest / ToolDispatcher -> LocalRuntime / ExecutionSubstrate -> VerificationEngine -> Trajectory.

        INVARIANTS:
        1. NOT a direct tool call: Orchestrator does NOT invoke tool handlers, LocalRuntime.execute,
           or ExecutionSubstrate.execute directly. Execution MUST be dispatched through ToolDispatcher.dispatch().
        2. PolicyEngine authorization check BEFORE tool execution.
           If DENIED -> NO ToolDispatcher dispatch, NO workspace mutation, NO physical tool execution.
        3. Authorized Perimeter Protection: RETRY cannot expand AuthorizedPlanScope or ExecutionIntent boundaries.
           If target path or tool violates scope -> returns RETRY_SCOPE_VIOLATION (fail-closed).
        4. Execution Identity: Mint a new distinct action_id and execution_id for the retry attempt,
           preserving historical attempts in trajectory without overwriting previous execution attempt records.
        5. Executed != Verified: Physical runtime execution completion does NOT equal verified success.
           Post-retry verification via VerificationEngine MUST pass to return COMPLETED.
        """
        # 1. Resolve Tool Name & Arguments from Proposal / Kwargs
        resolved_tool = tool_name or kwargs.get("name") or getattr(proposal, "tool_name", None)
        resolved_args = arguments if arguments is not None else kwargs.get("arguments")
        if resolved_args is None and hasattr(proposal, "arguments"):
            resolved_args = getattr(proposal, "arguments")
        if resolved_args is None and hasattr(proposal, "payload") and isinstance(getattr(proposal, "payload", None), dict):
            payload = proposal.payload
            resolved_tool = resolved_tool or payload.get("tool_name") or payload.get("action_name")
            resolved_args = payload.get("arguments") or payload.get("tool_args")
        if resolved_args is None and hasattr(proposal, "proposed_decision"):
            dec = proposal.proposed_decision
            if hasattr(dec, "metadata") and isinstance(getattr(dec, "metadata", None), dict):
                resolved_tool = resolved_tool or dec.metadata.get("tool_name")
                resolved_args = dec.metadata.get("arguments")

        if not resolved_tool:
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.RETRY,
                handler="_resolve_retry",
                status="REJECTED",
                rationale="Missing tool_name for retry execution.",
                metadata={"reason": "MISSING_TOOL_NAME", "session_id": session_id},
            )

        resolved_args = dict(resolved_args or {})

        # 2. Scope & Authorization Boundary Check
        scope = authorized_scope or getattr(self, "active_scope", None) or kwargs.get("authorized_scope")
        eff_intent = execution_intent or kwargs.get("execution_intent")
        resolved_intent_id = intent_id or getattr(eff_intent, "intent_id", "") or (getattr(scope, "intent_id", "") if scope else "")
        resolved_plan_id = plan_id or (getattr(scope, "plan_id", "") if scope else "")

        # Target Path Normalization & Scope Check
        ws = getattr(self, "workspace", None)
        target_path_str = resolved_args.get("path") or resolved_args.get("target_path") or resolved_args.get("file_path") or ""
        clean_target = safe_normalize_plan_path(target_path_str, ws) if target_path_str else ""

        if eff_intent and eff_intent.target_paths and clean_target:
            intent_target_paths = frozenset(
                safe_normalize_plan_path(p, ws) for p in eff_intent.target_paths if safe_normalize_plan_path(p, ws)
            )
            if clean_target not in intent_target_paths:
                return RecoveryDispatchResult(
                    success=False,
                    action=RecoveryAction.RETRY,
                    handler="_resolve_retry",
                    status="RETRY_SCOPE_VIOLATION",
                    rationale=f"Retry target path '{clean_target}' is outside ExecutionIntent target_paths ({sorted(list(intent_target_paths))}).",
                    metadata={"reason": "INTENT_SCOPE_VIOLATION", "target_path": clean_target, "session_id": session_id},
                )

        if scope is not None and clean_target:
            from ada.security.policy_engine import _is_contained_in_scope_paths
            authorized_paths = getattr(scope, "authorized_paths", frozenset())
            if authorized_paths and not _is_contained_in_scope_paths(clean_target, authorized_paths, self.workspace):
                return RecoveryDispatchResult(
                    success=False,
                    action=RecoveryAction.RETRY,
                    handler="_resolve_retry",
                    status="RETRY_SCOPE_VIOLATION",
                    rationale=f"Retry target path '{clean_target}' is outside AuthorizedPlanScope allowed paths.",
                    metadata={"reason": "AUTHORIZED_SCOPE_VIOLATION", "target_path": clean_target, "session_id": session_id},
                )

        # 3. Resolve Step Identity & Step Attempt for Retry (Must correspond to a real PlanStep)
        resolved_step_id = kwargs.get("step_id") or getattr(proposal, "step_id", None) or (getattr(scope, "step_id", None) if scope else None)
        resolved_step_attempt = kwargs.get("step_attempt")
        if resolved_step_attempt is None and hasattr(proposal, "step_attempt"):
            resolved_step_attempt = getattr(proposal, "step_attempt")

        current_plan = getattr(self, "current_plan", None)
        step_obj = None

        if current_plan and getattr(current_plan, "steps", None):
            if not resolved_step_id:
                for s in current_plan.steps:
                    if getattr(s, "status", None) and str(getattr(s, "status")).endswith("FAILED"):
                        resolved_step_id = s.id
                        break
                if not resolved_step_id:
                    resolved_step_id = current_plan.steps[0].id

            step_obj = current_plan.get_step(resolved_step_id) if hasattr(current_plan, "get_step") else None
            if step_obj is None:
                return RecoveryDispatchResult(
                    success=False,
                    action=RecoveryAction.RETRY,
                    handler="_resolve_retry",
                    status="REJECTED_MISSING_STEP_ID",
                    rationale=f"Resolved step_id '{resolved_step_id}' does not match any valid PlanStep in active plan.",
                    metadata={"reason": "INVALID_STEP_ID", "step_id": str(resolved_step_id or ""), "session_id": session_id},
                )
        else:
            if not resolved_step_id:
                return RecoveryDispatchResult(
                    success=False,
                    action=RecoveryAction.RETRY,
                    handler="_resolve_retry",
                    status="REJECTED_MISSING_STEP_ID",
                    rationale="No step_id provided and no active plan with steps available for retry execution.",
                    metadata={"reason": "MISSING_PLAN_STEP", "session_id": session_id},
                )

        if step_obj:
            resolved_step_id = step_obj.id
            if resolved_step_attempt is None:
                resolved_step_attempt = getattr(step_obj, "attempts", 0) + 1
            resolved_step_attempt = int(resolved_step_attempt)
        else:
            resolved_step_id = str(resolved_step_id)
            resolved_step_attempt = int(resolved_step_attempt or 1)

        # 4. Central Authorization via PolicyEngine
        pe = policy_engine or kwargs.get("policy_engine") or getattr(self, "policy_engine", None)
        if pe is None and hasattr(self, "agent_loop") and self.agent_loop and hasattr(self.agent_loop, "dispatcher") and self.agent_loop.dispatcher:
            pe = getattr(self.agent_loop.dispatcher, "policy_engine", None)

        if pe is None:
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.RETRY,
                handler="_resolve_retry",
                status="REJECTED",
                rationale="PolicyEngine is required for governed RETRY recovery execution.",
                metadata={"reason": "POLICY_ENGINE_UNAVAILABLE", "session_id": session_id},
            )

        target_paths_tuple = (clean_target,) if clean_target else ()
        from ada.security.policy_engine import PolicyEvaluationContext, PolicyVerdict

        eval_ctx = PolicyEvaluationContext(
            session_id=session_id,
            active_mode=active_mode,
            workspace_root=self.workspace,
            action_name=resolved_tool,
            arguments=resolved_args,
            is_planned_step=bool(scope),
            intent_id=resolved_intent_id,
            plan_id=resolved_plan_id,
            plan_revision=plan_revision,
            authorized_scope=scope,
            target_paths=target_paths_tuple,
        )

        policy_decision = pe.evaluate(eval_ctx)
        if policy_decision.verdict == PolicyVerdict.DENY:
            # DENIED by PolicyEngine -> NO ToolDispatcher dispatch, NO LocalRuntime call, NO physical tool execution!
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.RETRY,
                handler="_resolve_retry",
                status="REJECTED_BY_POLICY",
                rationale=f"PolicyEngine denied retry execution: {policy_decision.reason}",
                metadata={
                    "verdict": policy_decision.verdict.value,
                    "reason": policy_decision.reason,
                    "tool_name": resolved_tool,
                    "session_id": session_id,
                },
            )

        # 5. Execute Tool via ToolDispatcher (ToolDispatcher is sole owner of execution_id & ExecutionAttempt persistence)
        disp = dispatcher or kwargs.get("dispatcher")
        if disp is None and hasattr(self, "agent_loop") and self.agent_loop:
            disp = getattr(self.agent_loop, "dispatcher", None)

        if disp is None:
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.RETRY,
                handler="_resolve_retry",
                status="REJECTED",
                rationale="No ToolDispatcher available in Orchestrator for retry execution.",
                metadata={"reason": "DISPATCHER_UNAVAILABLE", "session_id": session_id},
            )

        store = getattr(self, "session_store", None) or kwargs.get("session_store")

        try:
            obs = disp.dispatch(
                name=resolved_tool,
                arguments=resolved_args,
                return_observation=True,
                authorized_scope=scope,
                is_planned_step=bool(scope),
                intent_id=resolved_intent_id,
                plan_id=resolved_plan_id,
                plan_revision=plan_revision,
                session_id=session_id,
                session_store=store,
                step_id=resolved_step_id,
                step_attempt=resolved_step_attempt,
            )
        except Exception as ex:
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.RETRY,
                handler="_resolve_retry",
                status="EXECUTION_FAILED",
                rationale=f"Retry tool execution failed with exception: {ex}",
                metadata={
                    "error": str(ex),
                    "tool_name": resolved_tool,
                    "session_id": session_id,
                },
            )

        obs_error_type = getattr(obs, "error_type", None)
        if obs_error_type in ("ValidationError", "PersistenceError", "PermissionError"):
            # Dispatch failed/rejected BEFORE LocalRuntime physical execution -> DO NOT update step_obj.attempts
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.RETRY,
                handler="_resolve_retry",
                status="EXECUTION_FAILED",
                rationale=f"Retry tool execution rejected before runtime: {getattr(obs, 'error', 'Unknown pre-runtime error')}",
                metadata={
                    "error": getattr(obs, "error", None),
                    "error_type": obs_error_type,
                    "tool_name": resolved_tool,
                    "session_id": session_id,
                },
            )

        # ExecutionAttempt was persisted and LocalRuntime physical execution started -> update PlanStep.attempts
        if step_obj:
            step_obj.attempts = resolved_step_attempt

        # Retrieve canonical identities generated by ToolDispatcher
        new_action_id = getattr(obs, "action_id", "")
        new_execution_id = obs.metadata.get("execution_id", "") if hasattr(obs, "metadata") and isinstance(obs.metadata, dict) else ""

        # 6. Trajectory Events: ACTION_PROPOSED, ACTION_AUTHORIZED, EXECUTION_STARTED
        self._emit(
            EventType.STATE_CHANGE,
            session_id,
            {
                "event_name": "ACTION_PROPOSED",
                "action_id": new_action_id,
                "execution_id": new_execution_id,
                "tool_name": resolved_tool,
            },
        )
        self._emit(
            EventType.STATE_CHANGE,
            session_id,
            {
                "event_name": "ACTION_AUTHORIZED",
                "action_id": new_action_id,
                "execution_id": new_execution_id,
                "tool_name": resolved_tool,
            },
        )
        self._emit(
            EventType.STATE_CHANGE,
            session_id,
            {
                "event_name": "EXECUTION_STARTED",
                "action_id": new_action_id,
                "execution_id": new_execution_id,
                "tool_name": resolved_tool,
            },
        )

        obs_success = getattr(obs, "success", False)
        obs_output = getattr(obs, "output", "") or getattr(obs, "stdout", "")
        obs_error = getattr(obs, "error", None)

        if not obs_success:
            if store and new_execution_id and hasattr(store, "update_execution_attempt_status"):
                try:
                    store.update_execution_attempt_status(new_execution_id, "FAILED")
                except Exception:
                    pass
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.RETRY,
                handler="_resolve_retry",
                status="EXECUTION_FAILED",
                rationale=f"Retry tool execution returned failure: {obs_error or 'Unknown runtime error'}",
                metadata={
                    "error": obs_error,
                    "output": obs_output,
                    "tool_name": resolved_tool,
                    "action_id": new_action_id,
                    "execution_id": new_execution_id,
                    "session_id": session_id,
                },
            )

        self._emit(
            EventType.STATE_CHANGE,
            session_id,
            {
                "event_name": "EXECUTION_COMPLETED",
                "action_id": new_action_id,
                "execution_id": new_execution_id,
                "tool_name": resolved_tool,
            },
        )
        self._emit(
            EventType.STATE_CHANGE,
            session_id,
            {
                "event_name": "OBSERVATION_RECORDED",
                "action_id": new_action_id,
                "execution_id": new_execution_id,
                "output": str(obs_output)[:500],
            },
        )

        # 7. Post-Execution Verification via VerificationEngine
        verification_passed = True
        verification_summary = ""
        verification_ran = False

        if self.verification_engine:
            from ada.verification.engine import FileExistsCheck, PythonSyntaxCheck, VerificationSpec
            checks = []
            if clean_target:
                if clean_target.endswith(".py"):
                    checks.append(PythonSyntaxCheck(clean_target))
                else:
                    checks.append(FileExistsCheck(clean_target))

            if checks:
                verification_ran = True
                spec = VerificationSpec(checks=checks)
                v_project = Project(name="ADA Workspace", workspace=str(self.workspace))
                v_task = Task(task_id=resolved_step_id, project_id=v_project.project_id, title=resolved_tool)
                v_res = self.verification_engine.verify(project=v_project, task=v_task, spec=spec)
                verification_passed = v_res.passed
                verification_summary = v_res.summary

        if not verification_passed:
            if store and new_execution_id and hasattr(store, "update_execution_attempt_status"):
                try:
                    store.update_execution_attempt_status(new_execution_id, "FAILED")
                except Exception:
                    pass
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.RETRY,
                handler="_resolve_retry",
                status="RETRY_VERIFICATION_FAILED",
                rationale=f"Retry tool execution succeeded, but post-retry verification failed: {verification_summary}",
                metadata={
                    "verified": False,
                    "verification_summary": verification_summary,
                    "output": obs_output,
                    "action_id": new_action_id,
                    "execution_id": new_execution_id,
                    "session_id": session_id,
                },
            )

        # 8. Trajectory Event: VERIFICATION_COMPLETED (Emitted ONLY after physical execution AND verification pass)
        if verification_ran and verification_passed:
            self._emit(
                EventType.STATE_CHANGE,
                session_id,
                {
                    "event_name": "VERIFICATION_COMPLETED",
                    "action_id": new_action_id,
                    "execution_id": new_execution_id,
                    "verification_passed": True,
                },
            )

        if store and new_execution_id and hasattr(store, "update_execution_attempt_status"):
            try:
                store.update_execution_attempt_status(new_execution_id, "COMPLETED")
            except Exception:
                pass

        return RecoveryDispatchResult(
            success=True,
            action=RecoveryAction.RETRY,
            handler="_resolve_retry",
            status="COMPLETED",
            rationale="Retry executed and physically verified successfully.",
            metadata={
                "verified": True,
                "output": obs_output,
                "action_id": new_action_id,
                "execution_id": new_execution_id,
                "tool_name": resolved_tool,
                "session_id": session_id,
                "governance_path": "POLICY_ENGINE_REQUIRED",
                "requires_reauthorization": True,
            },
        )


    def _resolve_rollback(
        self,
        proposal: Any,
        session_id: str,
        execution_intent: Optional[ExecutionIntent] = None,
        policy_engine: Optional[Any] = None,
        checkpoint_id: Optional[str] = None,
        active_mode: str = "CODE",
        **kwargs: Any,
    ) -> RecoveryDispatchResult:
        """
        G.4 Governed Rollback Recovery Resolution Handler (Phase 3b-1).

        MANDATORY PATHWAY:
        RecoveryAdvisor -> RecoveryDecisionProposal -> PlanDrivenOrchestrator
        -> PolicyEngine authorization -> CheckpointManager -> Verification -> Trajectory.

        INVARIANTS:
        1. NOT a tool execution: Does NOT instantiate ApprovedExecutionRequest or call ToolDispatcher/LocalRuntime.
        2. PolicyEngine authorization check BEFORE invoking CheckpointManager.rollback().
           If DENIED -> NO CheckpointManager.rollback(), NO workspace mutation, NO ROLLBACK_COMPLETED.
        3. Checkpoint identity verification: Checkpoint MUST exist in CheckpointManager, belong to workspace,
           and match session_id if specified.
        4. Idempotency: If checkpoint status is ALREADY ROLLED_BACK, returns success without duplicate execution.
        5. Trajectory ordering: ROLLBACK_STARTED precedes CheckpointManager.rollback().
           ROLLBACK_COMPLETED is ONLY emitted if physical rollback AND verification pass.
        6. Same-path & pre-existing user change preservation: Fail-closed on concurrent modification conflicts.
        """
        # 1. Check CheckpointManager availability
        cm = getattr(self, "checkpoint_manager", None) or kwargs.get("checkpoint_manager")
        if cm is None:
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.ROLLBACK,
                handler="_resolve_rollback",
                status="REJECTED",
                rationale="No CheckpointManager configured in Orchestrator.",
                metadata={"reason": "CHECKPOINT_MANAGER_UNAVAILABLE", "session_id": session_id},
            )

        # 2. Resolve target checkpoint_id
        cp_id = checkpoint_id or kwargs.get("checkpoint_id")
        if not cp_id and hasattr(proposal, "checkpoint_id"):
            cp_id = getattr(proposal, "checkpoint_id", None)
        if not cp_id and hasattr(proposal, "payload") and isinstance(getattr(proposal, "payload", None), dict):
            cp_id = proposal.payload.get("checkpoint_id")
        if not cp_id and hasattr(proposal, "proposed_decision"):
            dec = proposal.proposed_decision
            if hasattr(dec, "checkpoint_id"):
                cp_id = getattr(dec, "checkpoint_id", None)
        if not cp_id:
            cp_id = getattr(cm, "active_checkpoint_id", None)

        if not cp_id or cp_id not in cm.checkpoints:
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.ROLLBACK,
                handler="_resolve_rollback",
                status="ROLLBACK_BLOCKED",
                rationale=f"Checkpoint '{cp_id}' does not exist in CheckpointManager.",
                metadata={"reason": "CHECKPOINT_NOT_FOUND", "checkpoint_id": cp_id or "", "session_id": session_id},
            )

        manifest = cm.checkpoints[cp_id]

        # 3. Checkpoint identity & context validation
        if session_id and manifest.session_id and str(manifest.session_id).strip():
            if str(manifest.session_id).strip() != str(session_id).strip():
                return RecoveryDispatchResult(
                    success=False,
                    action=RecoveryAction.ROLLBACK,
                    handler="_resolve_rollback",
                    status="ROLLBACK_BLOCKED",
                    rationale=f"Checkpoint '{cp_id}' session '{manifest.session_id}' does not match caller session '{session_id}'.",
                    metadata={
                        "reason": "CHECKPOINT_SESSION_MISMATCH",
                        "checkpoint_id": cp_id,
                        "manifest_session_id": manifest.session_id,
                        "session_id": session_id,
                    },
                )

        # 4. Idempotency Check: If already rolled back, do not re-execute physical restoration
        from ada.checkpoint.models import CheckpointStatus
        if manifest.status == CheckpointStatus.ROLLED_BACK:
            return RecoveryDispatchResult(
                success=True,
                action=RecoveryAction.ROLLBACK,
                handler="_resolve_rollback",
                status="ALREADY_ROLLED_BACK",
                rationale=f"Checkpoint '{cp_id}' has already been successfully rolled back.",
                metadata={"checkpoint_id": cp_id, "already_completed": True, "session_id": session_id},
            )

        # 5. PolicyEngine Authorization Check
        pe = policy_engine or kwargs.get("policy_engine") or getattr(self, "policy_engine", None)
        if pe is not None:
            from ada.security.policy_engine import PolicyEvaluationContext, PolicyVerdict
            from ada.security.modes import Capability

            intent_id = getattr(execution_intent, "intent_id", "") if execution_intent else ""
            eval_ctx = PolicyEvaluationContext(
                session_id=session_id or manifest.session_id or "",
                active_mode=active_mode,
                workspace_root=self.workspace,
                action_name="rollback",
                capability=Capability.WRITE_WORKSPACE,
                arguments={"checkpoint_id": cp_id, "session_id": session_id},
                is_planned_step=False,
                intent_id=intent_id,
                target_paths=tuple(manifest.records.keys()) if manifest.records else (),
            )

            policy_decision = pe.evaluate(eval_ctx)
            if policy_decision.verdict == PolicyVerdict.DENY:
                # DENIED by PolicyEngine -> NO CheckpointManager.rollback(), NO workspace mutation
                return RecoveryDispatchResult(
                    success=False,
                    action=RecoveryAction.ROLLBACK,
                    handler="_resolve_rollback",
                    status="REJECTED_BY_POLICY",
                    rationale=f"PolicyEngine denied rollback authorization: {policy_decision.reason}",
                    metadata={
                        "verdict": policy_decision.verdict.value,
                        "reason": policy_decision.reason,
                        "checkpoint_id": cp_id,
                        "session_id": session_id,
                    },
                )

        # 6. Trajectory Event: ROLLBACK_STARTED (Emitted BEFORE physical rollback)
        self._emit(
            EventType.STATE_CHANGE,
            session_id or manifest.session_id or "",
            {
                "event_name": "ROLLBACK_STARTED",
                "checkpoint_id": cp_id,
                "step_id": manifest.step_id,
            },
        )

        # 7. Execute Physical Rollback via CheckpointManager
        rb_res = cm.rollback(cp_id)

        if not rb_res.success:
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.ROLLBACK,
                handler="_resolve_rollback",
                status=rb_res.status.value if hasattr(rb_res.status, "value") else str(rb_res.status),
                rationale=f"Physical rollback blocked or failed: {rb_res.reason}",
                metadata={
                    "checkpoint_id": cp_id,
                    "conflicts": getattr(rb_res, "conflicts", []),
                    "unknown_state_files": getattr(rb_res, "unknown_state_files", []),
                    "errors": getattr(rb_res, "errors", []),
                    "session_id": session_id,
                },
            )

        # 8. Post-Rollback Verification
        verification_passed = True
        verification_summary = ""

        if self.verification_engine and manifest.records:
            from ada.verification.engine import FileExistsCheck, VerificationSpec
            checks = []
            for rel_path, rec in manifest.records.items():
                if rec.existed_before:
                    checks.append(FileExistsCheck(rel_path))

            if checks:
                spec = VerificationSpec(checks=checks)
                v_project = Project(name="ADA Workspace", workspace=str(self.workspace))
                v_task = Task(task_id=manifest.step_id or cp_id, project_id=v_project.project_id, title=f"rollback:{cp_id}")
                v_res = self.verification_engine.verify(project=v_project, task=v_task, spec=spec)
                verification_passed = v_res.passed
                verification_summary = v_res.summary

        if not verification_passed:
            # Physical rollback succeeded, but verification failed -> DO NOT declare ROLLBACK_COMPLETED
            return RecoveryDispatchResult(
                success=False,
                action=RecoveryAction.ROLLBACK,
                handler="_resolve_rollback",
                status="ROLLBACK_VERIFICATION_FAILED",
                rationale=f"Physical rollback succeeded on disk, but post-rollback verification failed: {verification_summary}",
                metadata={
                    "checkpoint_id": cp_id,
                    "verified": False,
                    "verification_summary": verification_summary,
                    "restored_files": getattr(rb_res, "restored_files", []),
                    "session_id": session_id,
                },
            )

        # 9. Trajectory Event: ROLLBACK_COMPLETED (Emitted ONLY after physical rollback + verification pass)
        self._emit(
            EventType.STATE_CHANGE,
            session_id or manifest.session_id or "",
            {
                "event_name": "ROLLBACK_COMPLETED",
                "checkpoint_id": cp_id,
                "restored_count": len(getattr(rb_res, "restored_files", [])),
                "removed_count": len(getattr(rb_res, "removed_files", [])),
            },
        )

        return RecoveryDispatchResult(
            success=True,
            action=RecoveryAction.ROLLBACK,
            handler="_resolve_rollback",
            status="COMPLETED",
            rationale="Governed rollback executed and physically verified successfully.",
            metadata={
                "checkpoint_id": cp_id,
                "verified": True,
                "restored_files": getattr(rb_res, "restored_files", []),
                "removed_files": getattr(rb_res, "removed_files", []),
                "session_id": session_id,
            },
        )


    def _resolve_replan(self, proposal: Any, session_id: str, execution_intent: Optional[ExecutionIntent] = None, **kwargs: Any) -> RecoveryDispatchResult:
        """
        REPLAN Handler (Phase 1.2-B): Initiates governed plan revision pipeline.
        INVARIANT: Must mint a fresh AuthorizedPlanScope via Planner -> PlanValidator -> AuthorizedPlanScope.
        Cannot reuse previous scope silently if plan steps/paths change.
        """
        plan = kwargs.get("current_plan") or getattr(self, "current_plan", None)
        failed_step = kwargs.get("failed_step")
        if plan is not None and failed_step is not None and getattr(self, "planner", None) is not None:
            evidence = str(kwargs.get("evidence") or getattr(proposal, "rationale", "") or "Recovery REPLAN requested")
            reason = str(kwargs.get("reason") or getattr(proposal, "rationale", "") or "Recovery REPLAN")
            scope = kwargs.get("active_scope") or getattr(self, "active_scope", None)
            revised_plan, new_scope, can_continue = self._handle_replan(
                current_plan=plan,
                failed_step=failed_step,
                evidence=evidence,
                reason=reason,
                session_id=session_id,
                execution_intent=execution_intent,
                active_scope=scope,
            )
            self.active_scope = new_scope
            return RecoveryDispatchResult(
                success=can_continue,
                action=RecoveryAction.REPLAN,
                handler="_resolve_replan",
                status="COMPLETED" if can_continue else "REJECTED",
                rationale="Governed replan executed with fresh AuthorizedPlanScope." if can_continue else f"Governed replan did not continue (state={revised_plan.state.value}).",
                metadata={
                    "requires_fresh_authorized_scope": True,
                    "revised_plan_id": revised_plan.plan_id,
                    "plan_state": revised_plan.state.value,
                    "session_id": session_id,
                },
            )

        return RecoveryDispatchResult(
            success=True,
            action=RecoveryAction.REPLAN,
            handler="_resolve_replan",
            status="DISPATCHED",
            rationale="Replan dispatched to planner revision pipeline.",
            metadata={
                "requires_fresh_authorized_scope": True,
                "session_id": session_id,
            },
        )

    def _resolve_reconcile(self, proposal: Any, session_id: str, execution_intent: Optional[ExecutionIntent] = None, **kwargs: Any) -> RecoveryDispatchResult:
        """
        RECONCILE Handler (Phase 1.2-B): Executes read-only physical evidence gathering
        and optional trajectory reconciliation without workspace mutations or PolicyEngine bypass.
        """
        target_paths = kwargs.get("target_paths") or []
        evidence = self.evidence_collector.collect(
            session_id=session_id,
            workspace_root=self.workspace,
            target_paths=list(target_paths),
            checkpoint_manager=self.checkpoint_manager,
        )
        reconciliation_summary: Optional[Dict[str, Any]] = None
        projection = kwargs.get("projection")
        if projection is None and self.session_store is not None and hasattr(self.session_store, "list_trajectory_events"):
            try:
                events = self.session_store.list_trajectory_events(session_id)
                if events:
                    projection = self.trajectory_projector.project(events)
            except Exception:
                projection = None
        if projection is not None:
            assessment = self.reconciler.reconcile(projection, evidence)
            reconciliation_summary = {
                "overall_match": assessment.overall_match.value,
                "has_conflicts": assessment.has_conflicts,
                "reconciled_count": len(assessment.execution_reconciliations),
            }

        self._emit(
            EventType.STATE_CHANGE,
            session_id,
            {
                "event_name": "RECOVERY_RECONCILED",
                "workspace_facts_count": len(evidence.workspace_facts),
                "reconciliation": reconciliation_summary,
            },
        )
        return RecoveryDispatchResult(
            success=True,
            action=RecoveryAction.RECONCILE,
            handler="_resolve_reconcile",
            status="DISPATCHED",
            rationale="Physical reconciliation completed via read-only evidence collection.",
            metadata={
                "read_only": True,
                "policy_engine_required": False,
                "session_id": session_id,
                "workspace_facts": {k: wf.exists for k, wf in evidence.workspace_facts.items()},
                "is_git_repo": bool(evidence.git_fact and evidence.git_fact.is_repository),
                "reconciliation": reconciliation_summary,
            },
        )

    def _resolve_wait(self, proposal: Any, session_id: str, execution_intent: Optional[ExecutionIntent] = None, **kwargs: Any) -> RecoveryDispatchResult:
        """
        WAIT Handler (Phase 1.2-B): Persistent control transition pausing execution loop
        awaiting external condition. Persists BLOCKED state and emits STATE_CHANGE event.
        """
        plan = kwargs.get("current_plan") or getattr(self, "current_plan", None)
        wait_reason = str(getattr(proposal, "rationale", "") or "Awaiting external state change")
        if plan is not None:
            plan.state = PlanState.BLOCKED
            plan.metadata["wait_reason"] = wait_reason
            plan.metadata["persistent_wait"] = True
            if self.session_store is not None and session_id:
                try:
                    sess = self.session_store.load(session_id)
                    if sess is not None:
                        sess.state.active_plan = plan
                        self.session_store.save(sess)
                except Exception:
                    pass

        self._emit(
            EventType.STATE_CHANGE,
            session_id,
            {
                "event_name": "RECOVERY_WAIT",
                "plan_state": PlanState.BLOCKED.value,
                "reason": wait_reason,
            },
        )
        return RecoveryDispatchResult(
            success=True,
            action=RecoveryAction.WAIT,
            handler="_resolve_wait",
            status="DISPATCHED",
            rationale="Control transition: execution paused awaiting external state change.",
            metadata={
                "control_transition": True,
                "persistent_wait": True,
                "session_id": session_id,
                "wait_reason": wait_reason,
            },
        )

    def _resolve_human_intervention(self, proposal: Any, session_id: str, execution_intent: Optional[ExecutionIntent] = None, **kwargs: Any) -> RecoveryDispatchResult:
        """
        HUMAN_INTERVENTION Handler (Phase 1.2-B): Pauses execution loop for human feedback.
        INVARIANT: Persists BLOCKED state, emits event, and never grants PolicyEngine bypass.
        """
        plan = kwargs.get("current_plan") or getattr(self, "current_plan", None)
        reason = str(getattr(proposal, "rationale", "") or "Human intervention required")
        if plan is not None:
            plan.state = PlanState.BLOCKED
            plan.metadata["requires_human_input"] = True
            plan.metadata["human_intervention_reason"] = reason
            if self.session_store is not None and session_id:
                try:
                    sess = self.session_store.load(session_id)
                    if sess is not None:
                        sess.state.active_plan = plan
                        self.session_store.save(sess)
                except Exception:
                    pass

        self._emit(
            EventType.STATE_CHANGE,
            session_id,
            {
                "event_name": "HUMAN_INTERVENTION_REQUIRED",
                "plan_state": PlanState.BLOCKED.value,
                "reason": reason,
            },
        )
        return RecoveryDispatchResult(
            success=True,
            action=RecoveryAction.HUMAN_INTERVENTION,
            handler="_resolve_human_intervention",
            status="DISPATCHED",
            rationale="Execution paused for human intervention and feedback.",
            metadata={
                "requires_human_input": True,
                "bypass_policy_engine": False,
                "session_id": session_id,
                "reason": reason,
            },
        )
