"""
Project Orchestrator for ADA (Phase 11.6).

Orchestrates execution and verification of Tasks in a Project Plan.
Manages DAG dependencies, task state transitions, thread concurrency,
fail-fast behavior, and safe project cancellation.

Pure coordination engine: does NOT invoke low-level process execution functions directly.
"""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

import threading
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple, Union

from ada.task import TaskPriority, TaskStatus
from ada.executor import TaskExecutionResult, TaskExecutor
from ada.verification import VerificationEngine, VerificationResult, VerificationSpec

if TYPE_CHECKING:
    from ada.planner import Plan
    from ada.project import Project
    from ada.task import Task


class OrchestrationStatus(Enum):
    """Lifecycle and outcome states for a Project Orchestration run."""
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"

    @classmethod
    def from_str(cls, value: Union[str, OrchestrationStatus]) -> OrchestrationStatus:
        """Parses a string or enum into a valid OrchestrationStatus."""
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise TypeError(f"OrchestrationStatus must be string or enum, got {type(value).__name__}")
        cleaned = value.strip().upper()
        try:
            return cls[cleaned]
        except KeyError:
            allowed = [s.value for s in cls]
            raise ValueError(f"Invalid OrchestrationStatus: '{value}'. Allowed: {allowed}") from None


@dataclass(frozen=True)
class OrchestratorConfig:
    """Configuration options for ProjectOrchestrator."""
    max_concurrency: int = 2
    fail_fast: bool = True
    auto_verify: bool = True

    def __post_init__(self) -> None:
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")


@dataclass(frozen=True)
class OrchestrationResult:
    """Structured result of a project orchestration run."""
    project_id: str
    plan_id: str
    status: OrchestrationStatus
    started_at: str
    finished_at: str
    duration_ms: int
    task_results: Dict[str, TaskExecutionResult]
    verification_results: Dict[str, VerificationResult]
    completed_task_ids: List[str]
    failed_task_ids: List[str]
    blocked_task_ids: List[str]
    cancelled_task_ids: List[str]
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serializes OrchestrationResult to a dictionary."""
        return {
            "project_id": self.project_id,
            "plan_id": self.plan_id,
            "status": self.status.value,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
            "task_results": {tid: tr.to_dict() for tid, tr in self.task_results.items()},
            "verification_results": {tid: vr.to_dict() for tid, vr in self.verification_results.items()},
            "completed_task_ids": list(self.completed_task_ids),
            "failed_task_ids": list(self.failed_task_ids),
            "blocked_task_ids": list(self.blocked_task_ids),
            "cancelled_task_ids": list(self.cancelled_task_ids),
            "error": self.error,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> OrchestrationResult:
        """Deserializes OrchestrationResult from a dictionary."""
        task_res = {tid: TaskExecutionResult.from_dict(tr) for tid, tr in data.get("task_results", {}).items()}
        verif_res = {tid: VerificationResult.from_dict(vr) for tid, vr in data.get("verification_results", {}).items()}
        return cls(
            project_id=data["project_id"],
            plan_id=data["plan_id"],
            status=OrchestrationStatus.from_str(data["status"]),
            started_at=data.get("started_at", ""),
            finished_at=data.get("finished_at", ""),
            duration_ms=data.get("duration_ms", 0),
            task_results=task_res,
            verification_results=verif_res,
            completed_task_ids=data.get("completed_task_ids", []),
            failed_task_ids=data.get("failed_task_ids", []),
            blocked_task_ids=data.get("blocked_task_ids", []),
            cancelled_task_ids=data.get("cancelled_task_ids", []),
            error=data.get("error"),
            metadata=dict(data.get("metadata", {})),
        )


class ProjectOrchestrator:
    """
    Central Orchestrator for ADA Projects.
    Manages bounded thread concurrency, DAG task scheduling, TaskExecutor integration,
    VerificationEngine integration, fail-fast / fail-continue policies, and clean cancellation.
    """

    def __init__(
        self,
        executor: Optional[TaskExecutor] = None,
        verifier: Optional[VerificationEngine] = None,
        config: Optional[OrchestratorConfig] = None,
    ) -> None:
        self._executor = executor or TaskExecutor()
        self._verifier = verifier or VerificationEngine(executor=self._executor)
        self._config = config or OrchestratorConfig()
        self._cancelled = False
        self._lock = threading.Lock()

    def cancel(self) -> None:
        """Flags the orchestrator to cancel the project run."""
        with self._lock:
            self._cancelled = True

    def run(
        self,
        project: Project,
        plan: Plan,
        verification_specs: Optional[Dict[str, VerificationSpec]] = None,
        task_commands: Optional[Dict[str, Any]] = None,
        cancellation_signal: Optional[Any] = None,
    ) -> OrchestrationResult:
        """
        Orchestrates execution and verification of tasks in plan for project.
        """
        started_at = datetime.now(timezone.utc).isoformat()
        start_mono = time.monotonic()

        if cancellation_signal and hasattr(cancellation_signal, "register_callback"):
            cancellation_signal.register_callback(self.cancel)

        # 1. Validation
        if project is None or not hasattr(project, "workspace"):
            raise ValueError("Invalid Project instance")
        if plan is None or not hasattr(plan, "task_ids"):
            raise ValueError("Invalid Plan instance")
        if plan.project_id != project.project_id:
            raise ValueError(f"Plan project_id '{plan.project_id}' does not match Project '{project.project_id}'")

        plan.validate(project)
        # Preserve cancel() call if invoked prior to run()
        if not hasattr(self, "_cancelled"):
            self._cancelled = False

        v_specs = verification_specs or {}
        t_commands = task_commands or {}

        plan_task_ids = list(plan.task_ids)

        if self._cancelled:
            for tid in plan_task_ids:
                t = project.get_task(tid)
                if t and t.status in (TaskStatus.PENDING, TaskStatus.READY):
                    t.set_status(TaskStatus.CANCELLED)
            now = datetime.now(timezone.utc).isoformat()
            return OrchestrationResult(
                project_id=project.project_id,
                plan_id=plan.plan_id,
                status=OrchestrationStatus.CANCELLED,
                started_at=started_at,
                finished_at=now,
                duration_ms=0,
                task_results={},
                verification_results={},
                completed_task_ids=[],
                failed_task_ids=[],
                blocked_task_ids=[],
                cancelled_task_ids=list(plan_task_ids),
                error="Orchestration cancelled before start",
            )

        if not plan_task_ids:
            now = datetime.now(timezone.utc).isoformat()
            return OrchestrationResult(
                project_id=project.project_id,
                plan_id=plan.plan_id,
                status=OrchestrationStatus.COMPLETED,
                started_at=started_at,
                finished_at=now,
                duration_ms=0,
                task_results={},
                verification_results={},
                completed_task_ids=[],
                failed_task_ids=[],
                blocked_task_ids=[],
                cancelled_task_ids=[],
            )

        # State tracking structures protected by lock
        completed_task_ids: List[str] = []
        failed_task_ids: List[str] = []
        blocked_task_ids: List[str] = []
        cancelled_task_ids: List[str] = []

        task_results: Dict[str, TaskExecutionResult] = {}
        verification_results: Dict[str, VerificationResult] = {}

        scheduled_task_ids: Set[str] = set()

        priority_rank = {
            TaskPriority.CRITICAL: 0,
            TaskPriority.HIGH: 1,
            TaskPriority.NORMAL: 2,
            TaskPriority.LOW: 3,
        }

        def get_eligible_tasks() -> List[str]:
            """
            Identifies tasks whose dependencies are completed.
            Marks tasks as BLOCKED if a dependency failed or was blocked.
            Returns deterministic sorted list of task_ids.
            """
            with self._lock:
                if self._cancelled:
                    return []

                eligible: List[str] = []
                for tid in plan_task_ids:
                    if tid in scheduled_task_ids or tid in completed_task_ids or tid in failed_task_ids or tid in blocked_task_ids or tid in cancelled_task_ids:
                        continue

                    task = project.get_task(tid)
                    if not task:
                        continue

                    deps = [dep for dep in task.dependencies if dep in plan_task_ids]

                    # If dependency failed, blocked, or cancelled -> mark task BLOCKED
                    if any(dep in failed_task_ids or dep in blocked_task_ids or dep in cancelled_task_ids for dep in deps):
                        blocked_task_ids.append(tid)
                        if task.status not in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
                            task.set_status(TaskStatus.BLOCKED)
                        continue

                    if all(dep in completed_task_ids for dep in deps):
                        eligible.append(tid)

                # Deterministic sort: priority rank first, then task_id
                eligible.sort(key=lambda t_id: (priority_rank.get(project.get_task(t_id).priority, 2), t_id))
                return eligible

        max_workers = self._config.max_concurrency
        error_message: Optional[str] = None

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            active_futures: Dict[Future[Tuple[str, Optional[TaskExecutionResult], Optional[VerificationResult], Optional[str]]], str] = {}

            while True:
                with self._lock:
                    if self._cancelled:
                        for tid in plan_task_ids:
                            if tid not in scheduled_task_ids and tid not in completed_task_ids and tid not in failed_task_ids and tid not in blocked_task_ids and tid not in cancelled_task_ids:
                                cancelled_task_ids.append(tid)
                                t = project.get_task(tid)
                                if t and t.status in (TaskStatus.PENDING, TaskStatus.READY):
                                    t.set_status(TaskStatus.CANCELLED)
                        break

                # 1. Schedule eligible tasks up to max_concurrency
                eligible = get_eligible_tasks()

                with self._lock:
                    while eligible and len(active_futures) < max_workers and not self._cancelled:
                        tid = eligible.pop(0)
                        scheduled_task_ids.add(tid)
                        task = project.get_task(tid)

                        if task.status == TaskStatus.PENDING:
                            task.set_status(TaskStatus.READY)

                        cmd = t_commands.get(tid, ["python", "--version"])
                        v_spec = v_specs.get(tid)

                        future = pool.submit(
                            self._execute_and_verify_single_task,
                            project,
                            task,
                            cmd,
                            v_spec,
                        )
                        active_futures[future] = tid

                if not active_futures:
                    with self._lock:
                        processed = len(completed_task_ids) + len(failed_task_ids) + len(blocked_task_ids) + len(cancelled_task_ids)
                        if processed >= len(plan_task_ids) or self._cancelled:
                            break

                        # Check for remaining unprocessed tasks
                        unprocessed = [tid for tid in plan_task_ids if tid not in completed_task_ids and tid not in failed_task_ids and tid not in blocked_task_ids and tid not in cancelled_task_ids]
                        if unprocessed:
                            for tid in unprocessed:
                                blocked_task_ids.append(tid)
                                t = project.get_task(tid)
                                if t and t.status not in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
                                    t.set_status(TaskStatus.BLOCKED)
                            break

                # 2. Wait for at least one future to finish
                done, _ = wait(active_futures.keys(), return_when=FIRST_COMPLETED)

                for future in done:
                    tid = active_futures.pop(future)
                    try:
                        t_id, exec_res, verif_res, err_str = future.result()
                        with self._lock:
                            if exec_res:
                                task_results[t_id] = exec_res
                            if verif_res:
                                verification_results[t_id] = verif_res

                            exec_ok = bool(exec_res and exec_res.success)
                            verif_ok = bool(verif_res.passed) if verif_res else True

                            if exec_ok and verif_ok:
                                completed_task_ids.append(t_id)
                                task_obj = project.get_task(t_id)
                                if task_obj and task_obj.status != TaskStatus.COMPLETED:
                                    task_obj.set_status(TaskStatus.COMPLETED)
                            else:
                                failed_task_ids.append(t_id)
                                task_obj = project.get_task(t_id)
                                if task_obj and task_obj.status != TaskStatus.FAILED:
                                    task_obj.set_status(TaskStatus.FAILED)
                                if self._config.fail_fast:
                                    error_message = f"Task '{t_id}' failed execution or verification (fail_fast=True)"
                                    # Mark unstarted tasks as blocked
                                    for un_id in plan_task_ids:
                                        if un_id not in scheduled_task_ids and un_id not in completed_task_ids and un_id not in failed_task_ids and un_id not in blocked_task_ids and un_id not in cancelled_task_ids:
                                            blocked_task_ids.append(un_id)
                                            t = project.get_task(un_id)
                                            if t and t.status not in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
                                                t.set_status(TaskStatus.BLOCKED)
                    except Exception as ex:
                        with self._lock:
                            failed_task_ids.append(tid)
                            error_message = f"Worker exception on task '{tid}': {ex}"

        # 3. Finalize Status
        finished_at = datetime.now(timezone.utc).isoformat()
        duration_ms = int((time.monotonic() - start_mono) * 1000)

        with self._lock:
            if self._cancelled:
                final_status = OrchestrationStatus.CANCELLED
            elif failed_task_ids:
                final_status = OrchestrationStatus.FAILED
            elif blocked_task_ids and len(completed_task_ids) < len(plan_task_ids):
                final_status = OrchestrationStatus.BLOCKED
            else:
                final_status = OrchestrationStatus.COMPLETED

        return OrchestrationResult(
            project_id=project.project_id,
            plan_id=plan.plan_id,
            status=final_status,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
            task_results=task_results,
            verification_results=verification_results,
            completed_task_ids=completed_task_ids,
            failed_task_ids=failed_task_ids,
            blocked_task_ids=blocked_task_ids,
            cancelled_task_ids=cancelled_task_ids,
            error=error_message,
            metadata={
                "max_concurrency": max_workers,
                "fail_fast": self._config.fail_fast,
                "auto_verify": self._config.auto_verify,
            },
        )

    def _execute_and_verify_single_task(
        self,
        project: Project,
        task: Task,
        command: Any,
        verification_spec: Optional[VerificationSpec],
        cancellation_signal: Optional[Any] = None,
    ) -> Tuple[str, Optional[TaskExecutionResult], Optional[VerificationResult], Optional[str]]:
        """
        Executes a single task via TaskExecutor, then runs VerificationEngine if auto_verify enabled.
        """
        exec_res: Optional[TaskExecutionResult] = None
        verif_res: Optional[VerificationResult] = None
        err_str: Optional[str] = None

        try:
            exec_res = self._executor.execute(project=project, task=task, request=command, auto_complete=False, cancellation_signal=cancellation_signal)
        except Exception as ex:
            err_str = f"Execution exception: {ex}"

        if exec_res and exec_res.success and not getattr(exec_res, 'cancelled', False) and self._config.auto_verify:
            try:
                verif_res = self._verifier.verify(
                    project=project,
                    task=task,
                    execution_result=exec_res,
                    spec=verification_spec,
                )
            except Exception as vex:
                err_str = f"Verification exception: {vex}"

        return task.task_id, exec_res, verif_res, err_str
