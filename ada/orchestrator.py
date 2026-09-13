import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ada.events import Event, EventType
from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.core.models import Project, Task
from ada.planning.models import (
    PlanState,
    PlanStepState,
    PlanStep,
    StructuredPlan,
)
from ada.planning.planner import QwenPlanner
from ada.planning.validator import PlanValidator
from ada.tools.approvals import ApprovalState
from ada.verification.engine import (
    VerificationEngine,
    VerificationSpec,
    VerificationResult,
    FileExistsCheck,
)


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
        if self.pending_approval_store is None and hasattr(self.agent_loop, "dispatcher") and self.agent_loop.dispatcher:
            approvals = getattr(self.agent_loop.dispatcher, "approvals", None)
            self.pending_approval_store = getattr(approvals, "store", None)
        if self.pending_approval_store and getattr(self.pending_approval_store, "event_stream", None) is None and self.event_stream:
            self.pending_approval_store.event_stream = self.event_stream
        if self.event_stream is None and self.pending_approval_store and getattr(self.pending_approval_store, "event_stream", None):
            self.event_stream = self.pending_approval_store.event_stream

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

    def _build_step_verification_spec(
        self,
        step: PlanStep,
        verification_specs: Optional[Dict[str, VerificationSpec]],
    ) -> VerificationSpec:
        """Resolves the VerificationSpec for a given step."""
        if verification_specs and step.id in verification_specs:
            return verification_specs[step.id]
        if step.affected_paths:
            checks = [FileExistsCheck(p) for p in step.affected_paths if p]
            return VerificationSpec(checks)
        return VerificationSpec([])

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

        # Phase 1: Plan generation under execution_intent constraints
        import inspect
        try:
            plan_params = inspect.signature(self.planner.plan).parameters
            if "execution_intent" in plan_params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in plan_params.values()):
                initial_plan = self.planner.plan(objective, extra_context=extra_context, execution_intent=execution_intent)
            else:
                initial_plan = self.planner.plan(objective, extra_context=extra_context)
        except (TypeError, ValueError):
            initial_plan = self.planner.plan(objective, extra_context=extra_context)

        # Defensive enforcement: LLM / Dummy planners cannot relax ExecutionIntent restrictions
        if execution_intent and (execution_intent.read_only or not execution_intent.mutation_allowed):
            mutating_tools = {"apply_patch", "write_file", "create_file", "delete_file", "unlink"}
            for step in initial_plan.steps:
                step.allowed_tools = [t for t in step.allowed_tools if t not in mutating_tools]
                if not step.allowed_tools:
                    step.allowed_tools = ["read_files", "search"]

        if execution_intent:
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

            # 1. EXECUTE via AgentLoop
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
                        current_plan.state = PlanState.REPLANNING
                        self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": current_plan.state.value})
                        evidence = f"Step '{current_step.id}' execution failed: {current_step.last_error}"
                        try:
                            revised = self.planner.replan(
                                previous_plan=current_plan,
                                failed_step=current_step,
                                evidence=evidence,
                                reason=current_step.last_error,
                            )
                            self._merge_completed_steps(current_plan, revised)
                            self.validator.validate(revised)
                            current_plan = revised
                            current_plan.state = PlanState.RUNNING
                            self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": current_plan.state.value})
                            revisions_count += 1
                        except Exception as replan_err:
                            current_plan.state = PlanState.FAILED
                            current_plan.metadata["replan_error"] = str(replan_err)
                            self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": current_plan.state.value})
                            break
                    else:
                        current_plan.state = PlanState.FAILED
                        current_plan.metadata["failure_reason"] = "MAX_REVISIONS_EXCEEDED"
                        self._emit(EventType.STATE_CHANGE, session_id, {"plan_state": current_plan.state.value})
                        break
                    continue

            # 2. VERIFY via VerificationEngine
            project = Project(name="ADA Workspace", workspace=str(self.workspace))
            task = Task(
                task_id=current_step.id,
                project_id=project.project_id,
                title=current_step.objective,
                description=", ".join(current_step.verification_criteria),
            )
            step_vspec = self._build_step_verification_spec(current_step, verification_specs)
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
                    current_plan.state = PlanState.REPLANNING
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

                    try:
                        revised = self.planner.replan(
                            previous_plan=current_plan,
                            failed_step=current_step,
                            evidence=evidence,
                            reason=reason,
                        )
                        self._merge_completed_steps(current_plan, revised)
                        if execution_intent:
                            revised.execution_intent = execution_intent
                            revised.metadata["execution_intent"] = execution_intent.to_dict()
                            if execution_intent.read_only or not execution_intent.mutation_allowed:
                                mutating_tools = {"apply_patch", "write_file", "create_file", "delete_file", "unlink"}
                                for step in revised.steps:
                                    step.allowed_tools = [t for t in step.allowed_tools if t not in mutating_tools]
                                    if not step.allowed_tools:
                                        step.allowed_tools = ["read_files", "search"]
                        self.validator.validate(revised)
                        current_plan = revised
                        current_plan.state = PlanState.RUNNING
                        revisions_count += 1
                    except Exception as replan_err:
                        current_plan.state = PlanState.FAILED
                        current_plan.metadata["replan_error"] = str(replan_err)
                        break
                else:
                    current_plan.state = PlanState.FAILED
                    current_plan.metadata["failure_reason"] = "MAX_REVISIONS_EXCEEDED"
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
