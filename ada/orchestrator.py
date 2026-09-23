import os
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple, Union

from ada.events import Event, EventType
from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.core.models import Project, Task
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
        # A. If explicit VerificationSpec exists for this step.id: return it directly
        if verification_specs and step.id in verification_specs:
            return verification_specs[step.id]

        # B. If no explicit spec and no affected_paths: return empty spec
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

        return VerificationSpec(checks)

    def run_planned_task(
        self,
        objective: str,
        verification_specs: Optional[Dict[str, VerificationSpec]] = None,
        state: Optional[AgentState] = None,
        extra_context: str = "",
        execution_intent: Optional[Any] = None,
    ) -> OrchestratorResult:
        """
        Executes a planned task using PLAN -> EXECUTE -> VERIFY -> REPLAN.
        """
        if not extra_context and state:
            from ada.planning.policy import extract_conversation_context
            extra_context = extract_conversation_context(state)

        if execution_intent is None:
            from ada.planning.policy import extract_execution_intent
            active_mode = getattr(state, "active_mode", "CODE") if state else "CODE"
            execution_intent = extract_execution_intent(objective, active_mode=active_mode)

        if state and (not state.messages or state.messages[-1].get("content") != objective):
            state.messages.append({"role": "user", "content": objective})

        # Single Context Owner: Build initial ContextQuery and CompactContext
        repo_map_text = ""
        if getattr(self, "context_engine", None):
            try:
                from ada.context.models import ContextQuery
                c_query = ContextQuery(query=objective, workspace_root=self.workspace, max_tokens=1024)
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
        import inspect
        accepts_intent = False
        try:
            plan_params = inspect.signature(self.planner.plan).parameters
            accepts_intent = "execution_intent" in plan_params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in plan_params.values())
        except Exception:
            accepts_intent = False

        if accepts_intent:
            initial_plan = self.planner.plan(objective, extra_context=planner_extra_context, execution_intent=execution_intent)
        else:
            initial_plan = self.planner.plan(objective, extra_context=planner_extra_context)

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

        while current_plan.state in (PlanState.RUNNING, PlanState.REPLANNING):
            self._update_blocked_steps(current_plan)
            ready_steps = self._get_ready_steps(current_plan)

            if not ready_steps:
                all_completed = all(s.status == PlanStepState.COMPLETED for s in current_plan.steps)
                if all_completed and current_plan.steps:
                    current_plan.state = PlanState.COMPLETED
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

            # 1. EXECUTE via AgentLoop
            import inspect
            accepts_project_ctx = False
            try:
                target_fn = getattr(self.agent_loop.run, "side_effect", None) or self.agent_loop.run
                loop_params = inspect.signature(target_fn).parameters
                accepts_project_ctx = "project_context" in loop_params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in loop_params.values())
            except Exception:
                accepts_project_ctx = False

            if accepts_project_ctx:
                agent_output = self.agent_loop.run(current_step.objective, state=state, project_context=repo_map_text)
            else:
                agent_output = self.agent_loop.run(current_step.objective, state=state)

            # Check if AgentLoop terminated prematurely with error
            if hasattr(self.agent_loop, "_active_state") and self.agent_loop._active_state:
                st = self.agent_loop._active_state
                if st.termination and st.termination.reason != "completed":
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

        success = (current_plan.state == PlanState.COMPLETED)
        summary = "Planned task completed successfully." if success else f"Orchestrator finished with state {current_plan.state.value}."

        return OrchestratorResult(
            success=success,
            status=current_plan.state,
            summary=summary,
            executed_plan=current_plan,
            step_results=step_results,
            revisions_count=revisions_count,
            cancellation_reason=current_plan.metadata.get("cancellation_reason"),
        )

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
            self.validator.validate(revised)
        except Exception as val_err:
            revised.state = PlanState.FAILED
            revised.metadata["replan_error"] = f"Validation failed after replan: {val_err}"
            self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": revised.state.value})
            return revised, active_scope, False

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
