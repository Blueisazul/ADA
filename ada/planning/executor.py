# type: ignore
"""
Phase 24: Plan Executor for ADA 0.3.
Coordinates sequential execution of StructuredPlan steps using AgentLoop.
Manages step eligibility, state transitions, failure propagation, bounded replanning, and cancellation.
"""

from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Tuple

from ada.core.agent_loop import AgentLoop, AgentLoopState
from ada.execution.sandbox import CancellationSignal
from ada.planning.models import (
    PlanState,
    PlanStepState,
    PlanStep,
    StructuredPlan,
    PlanValidationError,
    PlanExecutionError,
)
from ada.planning.planner import QwenPlanner
from ada.planning.validator import PlanValidator
from ada.tools.executor import ToolExecutor
from ada.tools.registry import ToolRegistry
from ada.verification.engine import VerificationEngine


class PlanExecutor:
    """
    Controller layer driving StructuredPlan step execution through AgentLoop.
    Does NOT invoke subprocess or raw Win32 calls directly.
    """

    def __init__(
        self,
        workspace: Path,
        agent_loop: AgentLoop,
        planner: QwenPlanner,
        validator: PlanValidator,
        verification_engine: Optional[VerificationEngine] = None,
        max_plan_revisions: int = 3,
        cancellation_signal: Optional[CancellationSignal] = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.agent_loop = agent_loop
        self.planner = planner
        self.validator = validator
        self.verification_engine = verification_engine or VerificationEngine()
        self.max_plan_revisions = max_plan_revisions
        self.cancellation_signal = cancellation_signal

    def get_ready_steps(self, plan: StructuredPlan) -> List[PlanStep]:
        """
        Returns all PENDING steps whose dependencies are all COMPLETED.
        Deterministically sorted by step ID.
        """
        completed_ids = {s.id for s in plan.steps if s.status == PlanStepState.COMPLETED}
        ready: List[PlanStep] = []

        for step in plan.steps:
            if step.status == PlanStepState.PENDING:
                if all(dep in completed_ids for dep in step.dependencies):
                    ready.append(step)

        return sorted(ready, key=lambda s: s.id)

    def update_blocked_steps(self, plan: StructuredPlan) -> None:
        """
        Updates PENDING steps to BLOCKED if any of their dependencies have failed or been blocked.
        """
        failed_or_blocked_ids = {
            s.id for s in plan.steps if s.status in (
                PlanStepState.FAILED,
                PlanStepState.BLOCKED,
                PlanStepState.CANCELLED,
            )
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

    def execute_plan(
        self,
        plan: StructuredPlan,
        command: List[str],
    ) -> Tuple[PlanState, StructuredPlan]:
        """
        Executes a StructuredPlan sequentially, handling replanning and cancellation.
        """
        if self.cancellation_signal and self.cancellation_signal.is_cancelled():
            plan.state = PlanState.CANCELLED
            return PlanState.CANCELLED, plan

        # Validate initial plan
        self.validator.validate(plan)
        plan.state = PlanState.RUNNING

        original_tool_executor = getattr(self.agent_loop, "tool_executor", None)

        try:
            while plan.state in (PlanState.RUNNING, PlanState.REPLANNING):
                if self.cancellation_signal and self.cancellation_signal.is_cancelled():
                    self._cancel_remaining_steps(plan)
                    plan.state = PlanState.CANCELLED
                    break

                self.update_blocked_steps(plan)
                ready_steps = self.get_ready_steps(plan)

                if not ready_steps:
                    all_completed = all(s.status == PlanStepState.COMPLETED for s in plan.steps)
                    if all_completed:
                        plan.state = PlanState.COMPLETED
                    else:
                        plan.state = PlanState.FAILED
                    break

                current_step = ready_steps[0]
                current_step.status = PlanStepState.RUNNING
                current_step.attempts += 1

                # Configure step-restricted tool executor if tools specified
                step_tool_executor = self._create_step_tool_executor(
                    original_tool_executor, current_step.allowed_tools
                )
                if hasattr(self.agent_loop, "tool_executor"):
                    self.agent_loop.tool_executor = step_tool_executor

                # Execute step via AgentLoop
                final_loop_state, history = self.agent_loop.run(
                    current_step.objective,
                    command,
                    self.cancellation_signal,
                )

                if self.cancellation_signal and self.cancellation_signal.is_cancelled():
                    current_step.status = PlanStepState.CANCELLED
                    self._cancel_remaining_steps(plan)
                    plan.state = PlanState.CANCELLED
                    break

                if final_loop_state == AgentLoopState.COMPLETED:
                    current_step.status = PlanStepState.COMPLETED
                    current_step.result = "Step completed and verified."
                else:
                    current_step.status = PlanStepState.FAILED
                    last_diag = history[-1].diagnosis if history else "No execution history."
                    current_step.last_error = f"AgentLoop finished with state {final_loop_state.value}: {last_diag}"
                    self.update_blocked_steps(plan)

                    # Evidence-driven replanning check
                    if plan.revision < self.max_plan_revisions:
                        plan.state = PlanState.REPLANNING
                        evidence = f"Step '{current_step.id}' failed.\nDiagnosis: {last_diag}\nHistory count: {len(history)}"

                        try:
                            revised_plan = self.planner.replan(
                                previous_plan=plan,
                                failed_step=current_step,
                                evidence=evidence,
                                reason=current_step.last_error,
                            )
                            self.validator.validate(revised_plan)
                            plan = revised_plan
                            plan.state = PlanState.RUNNING
                        except Exception as replan_err:
                            plan.state = PlanState.FAILED
                            plan.metadata["replan_error"] = str(replan_err)
                            break
                    else:
                        plan.state = PlanState.FAILED
                        plan.metadata["failure_reason"] = "PLAN_REVISION_LIMIT_EXCEEDED"
                        break

            return plan.state, plan

        finally:
            # Restore original tool executor on AgentLoop
            if hasattr(self.agent_loop, "tool_executor"):
                self.agent_loop.tool_executor = original_tool_executor

    def _cancel_remaining_steps(self, plan: StructuredPlan) -> None:
        """Marks all non-completed steps as CANCELLED."""
        for s in plan.steps:
            if s.status in (PlanStepState.PENDING, PlanStepState.READY, PlanStepState.RUNNING):
                s.status = PlanStepState.CANCELLED

    def _create_step_tool_executor(
        self,
        base_executor: Optional[ToolExecutor],
        allowed_tools: List[str],
    ) -> Optional[ToolExecutor]:
        """
        Wraps/creates a ToolExecutor whose allowed tools are strictly restricted
        to the step's allowed_tools.
        """
        if not base_executor:
            return None

        if not allowed_tools:
            return base_executor

        clean_allowed = {t.strip().lower() for t in allowed_tools if t.strip()}
        if not clean_allowed:
            return base_executor

        # Create a step-filtered registry containing only allowed tools
        step_registry = ToolRegistry()
        for tool_name in clean_allowed:
            try:
                tool_inst = base_executor.registry.get(tool_name)
                step_registry.register(tool_inst)
            except Exception:
                pass

        step_exec = ToolExecutor(
            workspace=base_executor.workspace,
            registry=step_registry,
            policy=base_executor.policy,
            executor=base_executor.executor,
            max_output_chars=base_executor.max_output_chars,
        )
        return step_exec
