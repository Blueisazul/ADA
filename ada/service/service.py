"""
ADA Application Service Coordinator.
Orchestrates Planner, Project, Orchestrator, Executor, and VerificationEngine
behind the formal ADA Service Contract without direct process execution or policy bypasses.
"""

from __future__ import annotations

from datetime import datetime, timezone
import time
import typing
from typing import Any, Dict, List, Optional, Tuple, Union

from ada.executor import TaskExecutor
from ada.service.runtime import OrchestrationResult, OrchestrationStatus, OrchestratorConfig, ProjectOrchestrator
from ada.planner import Planner
from ada.project import Project
from ada.service.contract import CONTRACT_VERSION, ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.errors import ServiceError, ServiceErrorCategory, ServiceException
from ada.service.events import EventSink, InMemoryEventSink, ServiceEvent, ServiceEventType
from ada.verification import VerificationEngine


class ADAService:
    """
    Formal Application Service entry point for ADA.
    Translates ServiceRequest -> Core Execution -> ServiceResponse & Event Stream.
    """

    def __init__(
        self,
        executor: Optional[TaskExecutor] = None,
        verifier: Optional[VerificationEngine] = None,
        planner: Optional[Planner] = None,
        default_sink: Optional[EventSink] = None,
        persistence_store: Optional[Any] = None,
    ) -> None:
        self._executor = executor or TaskExecutor()
        self._verifier = verifier or VerificationEngine(executor=self._executor)
        self._planner = planner or Planner()
        self._default_sink = default_sink or InMemoryEventSink()
        self.persistence_store = persistence_store

    def handle(
        self,
        request: ServiceRequest,
        event_sink: Optional[EventSink] = None,
        task_commands: Optional[Dict[str, Any]] = None,
        verification_specs: Optional[Dict[str, Any]] = None,
        cancellation_signal: Optional[Any] = None,
    ) -> ServiceResponse:
        """
        Handles a ServiceRequest through the full ADA Core pipeline.
        Emits progress events and returns a structured ServiceResponse.
        """
        sink = event_sink or self._default_sink
        sequence_counter = 0

        def emit_evt(
            event_type: ServiceEventType,
            project_id: Optional[str] = None,
            task_id: Optional[str] = None,
            payload: Optional[Dict[str, Any]] = None,
        ) -> None:
            nonlocal sequence_counter
            sequence_counter += 1
            evt = ServiceEvent.create(
                request_id=request.request_id,
                sequence=sequence_counter,
                event_type=event_type,
                project_id=project_id,
                task_id=task_id,
                payload=payload,
            )
            sink.emit(evt)

        started_at = datetime.now(timezone.utc).isoformat()
        start_mono = time.monotonic()

        # Step 1: Validate Request & Emit ACCEPTED
        try:
            request.__post_init__()
        except Exception as val_err:
            error = ServiceError(
                code="ERR_INVALID_REQUEST",
                message=str(val_err),
                category=ServiceErrorCategory.VALIDATION,
                request_id=getattr(request, "request_id", "invalid"),
                retryable=False,
            )
            emit_evt(ServiceEventType.REQUEST_FAILED, payload={"error": error.to_dict()})
            return ServiceResponse(
                request_id=getattr(request, "request_id", "invalid"),
                project_id="",
                status=ServiceStatus.FAILED,
                success=False,
                objective=getattr(request, "objective", ""),
                summary=f"Validation error: {val_err}",
                errors=[error.to_dict()],
                started_at=started_at,
                finished_at=datetime.now(timezone.utc).isoformat(),
                duration_ms=int((time.monotonic() - start_mono) * 1000),
            )

        emit_evt(ServiceEventType.REQUEST_ACCEPTED, payload={"objective": request.objective, "workspace": str(request.workspace)})

        # Step 2: Initialize / Retrieve Project Aggregate Root
        try:
            project_name = request.metadata.get("project_name", f"proj_{request.request_id}")
            project = Project.create(
                name=project_name,
                workspace=request.workspace,
                project_id=request.project_id,
            )
            if self.persistence_store:
                try:
                    self.persistence_store.save_project(project)
                except Exception:
                    pass
        except Exception as prj_err:
            error = ServiceError(
                code="ERR_PROJECT_CREATION",
                message=f"Failed to initialize project: {prj_err}",
                category=ServiceErrorCategory.VALIDATION,
                request_id=request.request_id,
                retryable=False,
            )
            emit_evt(ServiceEventType.REQUEST_FAILED, payload={"error": error.to_dict()})
            return ServiceResponse(
                request_id=request.request_id,
                project_id="",
                status=ServiceStatus.FAILED,
                success=False,
                objective=request.objective,
                summary=f"Project creation failed: {prj_err}",
                errors=[error.to_dict()],
                started_at=started_at,
                finished_at=datetime.now(timezone.utc).isoformat(),
                duration_ms=int((time.monotonic() - start_mono) * 1000),
            )

        # Step 3: Planning Phase
        emit_evt(ServiceEventType.PLANNING_STARTED, project_id=project.project_id)
        try:
            plan = self._planner.create_plan(project, request.objective)
            if self.persistence_store:
                try:
                    self.persistence_store.save_project(project)
                    self.persistence_store.save_plan(plan)
                except Exception:
                    pass
            emit_evt(
                ServiceEventType.PLAN_CREATED,
                project_id=project.project_id,
                payload={"plan_id": plan.plan_id, "task_count": len(plan.task_ids)},
            )
        except Exception as plan_err:
            error = ServiceError(
                code="ERR_PLANNING_FAILED",
                message=f"Planner failed to generate plan: {plan_err}",
                category=ServiceErrorCategory.VALIDATION,
                request_id=request.request_id,
                retryable=False,
            )
            emit_evt(ServiceEventType.REQUEST_FAILED, project_id=project.project_id, payload={"error": error.to_dict()})
            return ServiceResponse(
                request_id=request.request_id,
                project_id=project.project_id,
                status=ServiceStatus.FAILED,
                success=False,
                objective=request.objective,
                summary=f"Planning failed: {plan_err}",
                errors=[error.to_dict()],
                started_at=started_at,
                finished_at=datetime.now(timezone.utc).isoformat(),
                duration_ms=int((time.monotonic() - start_mono) * 1000),
            )

        # Step 4: Configure & Run Orchestrator
        max_concurrency = request.options.get("max_concurrency", 2)
        fail_fast = request.options.get("fail_fast", True)
        auto_verify = request.options.get("auto_verify", True)

        orch_config = OrchestratorConfig(
            max_concurrency=max_concurrency,
            fail_fast=fail_fast,
            auto_verify=auto_verify,
        )

        orchestrator = ProjectOrchestrator(
            executor=self._executor,
            verifier=self._verifier,
            config=orch_config,
        )

        # Pre-emit TASK_STARTED for tasks as orchestrator executes
        for tid in plan.task_ids:
            emit_evt(ServiceEventType.TASK_STARTED, project_id=project.project_id, task_id=tid)

        orch_result: OrchestrationResult = orchestrator.run(
            project=project,
            plan=plan,
            task_commands=task_commands,
            verification_specs=verification_specs,
            cancellation_signal=cancellation_signal,
        )

        # Emit completion/failure events per task
        for tid in orch_result.completed_task_ids:
            emit_evt(ServiceEventType.TASK_COMPLETED, project_id=project.project_id, task_id=tid)
            if tid in orch_result.verification_results:
                vr = orch_result.verification_results[tid]
                if vr.passed:
                    emit_evt(ServiceEventType.VERIFICATION_PASSED, project_id=project.project_id, task_id=tid)
                else:
                    emit_evt(ServiceEventType.VERIFICATION_FAILED, project_id=project.project_id, task_id=tid)

        for tid in orch_result.failed_task_ids:
            emit_evt(ServiceEventType.TASK_FAILED, project_id=project.project_id, task_id=tid)
            if tid in orch_result.verification_results:
                vr = orch_result.verification_results[tid]
                if not vr.passed:
                    emit_evt(ServiceEventType.VERIFICATION_FAILED, project_id=project.project_id, task_id=tid)

        # Step 5: Format Final Response & Status
        finished_at = datetime.now(timezone.utc).isoformat()
        duration_ms = int((time.monotonic() - start_mono) * 1000)

        success = (orch_result.status == OrchestrationStatus.COMPLETED)
        if orch_result.status == OrchestrationStatus.COMPLETED:
            service_status = ServiceStatus.COMPLETED
            emit_evt(ServiceEventType.PROJECT_COMPLETED, project_id=project.project_id)
        elif orch_result.status == OrchestrationStatus.CANCELLED:
            service_status = ServiceStatus.CANCELLED
            emit_evt(ServiceEventType.REQUEST_CANCELLED, project_id=project.project_id)
        elif orch_result.status == OrchestrationStatus.BLOCKED:
            service_status = ServiceStatus.BLOCKED
            emit_evt(ServiceEventType.REQUEST_FAILED, project_id=project.project_id)
        else:
            service_status = ServiceStatus.FAILED
            emit_evt(ServiceEventType.REQUEST_FAILED, project_id=project.project_id)

        errors_list: List[Dict[str, Any]] = []
        if orch_result.error:
            s_err = ServiceError(
                code="ERR_ORCHESTRATION_FAILURE",
                message=orch_result.error,
                category=ServiceErrorCategory.EXECUTION,
                request_id=request.request_id,
                retryable=False,
            )
            errors_list.append(s_err.to_dict())

        summary_msg = (
            f"Objective completed successfully. ({len(orch_result.completed_task_ids)} tasks passed)"
            if success
            else f"Objective execution failed: {orch_result.error or 'One or more tasks failed'}"
        )

        return ServiceResponse(
            request_id=request.request_id,
            project_id=project.project_id,
            status=service_status,
            success=success,
            objective=request.objective,
            summary=summary_msg,
            plan_id=plan.plan_id,
            task_results={t_id: tr.to_dict() for t_id, tr in orch_result.task_results.items()},
            verification_results={t_id: vr.to_dict() for t_id, vr in orch_result.verification_results.items()},
            errors=errors_list,
            metadata={
                "completed_tasks": len(orch_result.completed_task_ids),
                "failed_tasks": len(orch_result.failed_task_ids),
                "blocked_tasks": len(orch_result.blocked_task_ids),
                "cancelled_tasks": len(orch_result.cancelled_task_ids),
            },
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
        )
