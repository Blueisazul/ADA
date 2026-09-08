# type: ignore
"""
ADA 0.3 Agent Loop Engine (Phase 19 & 20).
Provides governed, feedback-driven iteration: observe -> diagnose -> modify -> execute -> verify -> iterate.
Strictly delegates process execution to TaskExecutor and file access authorization to PathPolicy.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple, Union

from ada.execution.sandbox import (
    TaskExecutor,
    TaskExecutionRequest,
    TaskExecutionResult,
    CancellationSignal,
)
from ada.security.policy import (
    PathPolicy,
    PathTraversalError,
    WorkspaceViolationError,
)
from ada.core.models import Project, Task
from ada.verification.engine import VerificationEngine, VerificationResult


class AgentLoopState(str, Enum):
    """Explicit lifecycle states for AgentLoop."""
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    OBSERVING = "OBSERVING"
    DIAGNOSING = "DIAGNOSING"
    MODIFYING = "MODIFYING"
    TESTING = "TESTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    ITERATION_LIMIT = "ITERATION_LIMIT"


class AgentDecisionType(str, Enum):
    """Structured decision types produced by AgentReasoner."""
    CONTINUE = "CONTINUE"
    MODIFY = "MODIFY"
    RETRY = "RETRY"
    COMPLETE = "COMPLETE"
    FAIL = "FAIL"
    TOOL_CALL = "TOOL_CALL"


@dataclass(frozen=True)
class FileModificationRequest:
    """Governed file modification request."""
    path: Path
    replacement_content: str
    reason: str
    target_content: Optional[str] = None


@dataclass(frozen=True)
class AgentDecision:
    """Structured decision output from reasoner."""
    decision_type: AgentDecisionType
    reason: str
    modification_request: Optional[FileModificationRequest] = None
    next_command: Optional[List[str]] = None
    tool_request: Optional[Any] = None


@dataclass
class AgentIteration:
    """Full telemetry capture for a single loop iteration."""
    iteration_id: str
    attempt_number: int
    state: AgentLoopState
    input_objective: str
    action_command: Tuple[str, ...]
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    diagnosis: str = ""
    decision: Optional[AgentDecision] = None
    execution_success: bool = False
    verification_success: bool = False
    error: Optional[str] = None


class AgentReasoner(ABC):
    """Abstract reasoning interface for AgentLoop."""

    @abstractmethod
    def diagnose(
        self,
        objective: str,
        history: List[AgentIteration],
    ) -> Tuple[str, AgentDecision]:
        """Produces diagnosis text and next AgentDecision."""
        pass


class DeterministicReasoner(AgentReasoner):
    """
    Deterministic pattern-matching reasoner for testable, reproducible repairs.
    """

    def __init__(self, repair_rules: Optional[Dict[str, FileModificationRequest]] = None) -> None:
        self.repair_rules = repair_rules or {}

    def diagnose(
        self,
        objective: str,
        history: List[AgentIteration],
    ) -> Tuple[str, AgentDecision]:
        if not history:
            return "No execution history available.", AgentDecision(
                decision_type=AgentDecisionType.RETRY,
                reason="No execution history to diagnose."
            )

        last_iter = history[-1]
        combined_output = f"{last_iter.stdout}\n{last_iter.stderr}"

        for pattern, mod_req in self.repair_rules.items():
            if pattern in combined_output or pattern in objective:
                return (
                    f"Detected pattern '{pattern}'. Proposing file repair.",
                    AgentDecision(
                        decision_type=AgentDecisionType.MODIFY,
                        reason=f"Matched repair pattern '{pattern}'.",
                        modification_request=mod_req,
                    )
                )

        return (
            "Execution failed and no deterministic repair rule matched.",
            AgentDecision(
                decision_type=AgentDecisionType.RETRY,
                reason="Unrecognized failure mode."
            )
        )


class AgentLoop:
    """
    Governed Agent Loop Engine for ADA 0.3.
    Coordinates observe -> diagnose -> modify -> execute -> verify -> iterate.
    """

    def __init__(
        self,
        workspace: Path,
        task_executor: TaskExecutor,
        reasoner: AgentReasoner,
        verification_engine: Optional[VerificationEngine] = None,
        max_iterations: int = 5,
        tool_executor: Optional[Any] = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.task_executor = task_executor
        self.reasoner = reasoner
        self.verification_engine = verification_engine
        self.max_iterations = max_iterations
        self.path_policy = PathPolicy(self.workspace)
        self.tool_executor = tool_executor
        self.tool_call_count = 0

    def _apply_file_modification(self, req: FileModificationRequest) -> None:
        target_path = req.path if req.path.is_absolute() else self.workspace / req.path
        resolved_target = target_path.resolve()
        self.path_policy.validate_path(resolved_target)

        resolved_target.parent.mkdir(parents=True, exist_ok=True)
        if req.target_content and resolved_target.exists():
            current_text = resolved_target.read_text(encoding="utf-8")
            new_text = current_text.replace(req.target_content, req.replacement_content)
            resolved_target.write_text(new_text, encoding="utf-8")
        else:
            resolved_target.write_text(req.replacement_content, encoding="utf-8")

    def run(
        self,
        objective: str,
        initial_command: List[str],
        cancellation_signal: Optional[CancellationSignal] = None,
    ) -> Tuple[AgentLoopState, List[AgentIteration]]:
        """
        Executes the controlled Agent Loop.
        Returns: (final_state, iteration_history)
        """
        self.path_policy.validate_path(self.workspace)

        history: List[AgentIteration] = []
        current_command = list(initial_command)
        attempt_number = 1

        while attempt_number <= self.max_iterations:
            if cancellation_signal and cancellation_signal.is_cancelled():
                cancelled_iter = AgentIteration(
                    iteration_id=str(uuid.uuid4()),
                    attempt_number=attempt_number,
                    state=AgentLoopState.CANCELLED,
                    input_objective=objective,
                    action_command=tuple(current_command),
                    error="Cancellation signal received before iteration execution.",
                )
                history.append(cancelled_iter)
                return AgentLoopState.CANCELLED, history

            iter_record = AgentIteration(
                iteration_id=str(uuid.uuid4()),
                attempt_number=attempt_number,
                state=AgentLoopState.EXECUTING,
                input_objective=objective,
                action_command=tuple(current_command),
            )

            exec_req = TaskExecutionRequest.create(
                command=current_command,
                cwd=self.workspace,
                timeout_seconds=30.0,
            )
            dummy_project = Project(name='agent_loop_project', workspace=self.workspace, project_id='agent_loop_proj')
            dummy_task = Task(task_id='agent_loop_task', project_id='agent_loop_proj', title=objective)
            exec_res: TaskExecutionResult = self.task_executor.execute(
                dummy_project,
                dummy_task,
                exec_req,
                cancellation_signal=cancellation_signal,
            )

            iter_record.exit_code = exec_res.exit_code
            iter_record.stdout = exec_res.stdout
            iter_record.stderr = exec_res.stderr
            iter_record.execution_success = (exec_res.exit_code == 0)

            if exec_res.cancelled or (cancellation_signal and cancellation_signal.is_cancelled()):
                iter_record.state = AgentLoopState.CANCELLED
                history.append(iter_record)
                return AgentLoopState.CANCELLED, history

            if exec_res.exit_code == 0:
                iter_record.state = AgentLoopState.VERIFYING
                verification_ok = True
                if self.verification_engine:
                    v_res = self.verification_engine.verify(
                        project=dummy_project,
                        task=dummy_task,
                        project_id="agent_loop_project",
                        execution_result=exec_res,
                    )
                    verification_ok = v_res.passed

                iter_record.verification_success = verification_ok
                if verification_ok:
                    iter_record.state = AgentLoopState.COMPLETED
                    history.append(iter_record)
                    return AgentLoopState.COMPLETED, history

            iter_record.state = AgentLoopState.DIAGNOSING
            try:
                diagnosis_text, decision = self.reasoner.diagnose(objective, history + [iter_record])
            except Exception as ex:
                iter_record.error = f"Reasoner error: {ex}"
                iter_record.state = AgentLoopState.FAILED
                history.append(iter_record)
                return AgentLoopState.FAILED, history

            iter_record.diagnosis = diagnosis_text
            iter_record.decision = decision

            if decision.decision_type == AgentDecisionType.MODIFY and decision.modification_request:
                iter_record.state = AgentLoopState.MODIFYING
                try:
                    self._apply_file_modification(decision.modification_request)
                except (PathTraversalError, WorkspaceViolationError, Exception) as ex:
                    iter_record.error = f"File modification denied or failed: {ex}"
                    iter_record.state = AgentLoopState.FAILED
                    history.append(iter_record)
                    return AgentLoopState.FAILED, history

                if decision.next_command:
                    current_command = list(decision.next_command)

            elif decision.decision_type == AgentDecisionType.TOOL_CALL and decision.tool_request:
                iter_record.state = AgentLoopState.MODIFYING
                if not self.tool_executor:
                    from ada.tools.executor import ToolExecutor
                    self.tool_executor = ToolExecutor(self.workspace, executor=self.task_executor)

                t_res = self.tool_executor.execute_tool(
                    decision.tool_request,
                    self.tool_call_count,
                    cancellation_signal=cancellation_signal,
                )
                self.tool_call_count += 1

                iter_record.stdout = t_res.to_observation_string()
                iter_record.execution_success = t_res.success
                if not t_res.success and t_res.error and "budget exceeded" in t_res.error.lower():
                    iter_record.error = t_res.error
                    iter_record.state = AgentLoopState.FAILED
                    history.append(iter_record)
                    return AgentLoopState.FAILED, history

            elif decision.decision_type == AgentDecisionType.FAIL:
                iter_record.state = AgentLoopState.FAILED
                history.append(iter_record)
                return AgentLoopState.FAILED, history
            elif decision.decision_type in (AgentDecisionType.RETRY, AgentDecisionType.CONTINUE):
                iter_record.state = AgentLoopState.EXECUTING

            history.append(iter_record)
            attempt_number += 1

        limit_iter = AgentIteration(
            iteration_id=str(uuid.uuid4()),
            attempt_number=attempt_number,
            state=AgentLoopState.ITERATION_LIMIT,
            input_objective=objective,
            action_command=tuple(current_command),
            error="Reached maximum iteration limit.",
        )
        history.append(limit_iter)
        return AgentLoopState.ITERATION_LIMIT, history