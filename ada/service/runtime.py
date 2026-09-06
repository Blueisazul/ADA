"""
ADA vNext â€” Service Runtime, Event Store & Orchestration
Manages request processing, concurrent worker thread pool, SSE event streaming,
process cancellation signals, and local persistence delegation.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from ada.core.models import (
    Project, Plan, Task, TaskStatus, TaskPriority, ServiceRequest, ServiceResponse,
    ServiceStatus, ServiceEvent, ServiceEventType
)
from ada.execution.sandbox import TaskExecutor, TaskExecutionResult, CancellationSignal
from ada.verification.engine import VerificationEngine, VerificationResult, VerificationSpec
from ada.planner.engine import Planner
from ada.persistence.store import SQLitePersistenceStore

class ServiceRequestRegistry:
    def __init__(self, persistence_store: Optional[SQLitePersistenceStore] = None) -> None:
        self._lock = threading.Lock()
        self.persistence_store = persistence_store
        self._requests: Dict[str, ServiceRequest] = {}
        self._statuses: Dict[str, ServiceStatus] = {}
        self._responses: Dict[str, ServiceResponse] = {}
        self._cancellations: Dict[str, bool] = {}

    def register(self, request: ServiceRequest) -> None:
        with self._lock:
            self._requests[request.request_id] = request
            self._statuses[request.request_id] = ServiceStatus.ACCEPTED
            self._cancellations[request.request_id] = False
            if self.persistence_store:
                try:
                    self.persistence_store.save_request(request)
                except Exception as ex:
                    pass
                    pass

    def update_status(self, request_id: str, status: ServiceStatus) -> None:
        with self._lock:
            self._statuses[request_id] = status
            if self.persistence_store:
                try:
                    self.persistence_store.update_request_status(request_id, status)
                except Exception as ex:
                    pass
                    pass

    def set_response(self, response: ServiceResponse) -> None:
        with self._lock:
            self._responses[response.request_id] = response
            self._statuses[response.request_id] = response.status
            if self.persistence_store:
                try:
                    self.persistence_store.save_response(response)
                    self.persistence_store.update_request_status(response.request_id, response.status)
                except Exception as ex:
                    pass
                    pass

    def get_status(self, request_id: str) -> Optional[ServiceStatus]:
        with self._lock:
            if request_id in self._statuses:
                return self._statuses[request_id]
            if self.persistence_store:
                req = self.persistence_store.load_request(request_id)
                if req:
                    res = self.persistence_store.load_response(request_id)
                    st = res.status if res else ServiceStatus.ACCEPTED
                    self._statuses[request_id] = st
                    return st
            return None

    def get_response(self, request_id: str) -> Optional[ServiceResponse]:
        with self._lock:
            if request_id in self._responses:
                return self._responses[request_id]
            if self.persistence_store:
                res = self.persistence_store.load_response(request_id)
                if res:
                    self._responses[request_id] = res
                    return res
            return None

    def request_cancellation(self, request_id: str) -> bool:
        with self._lock:
            if request_id in self._requests:
                self._cancellations[request_id] = True
                return True
            return False

    def is_cancelled(self, request_id: str) -> bool:
        with self._lock:
            return self._cancellations.get(request_id, False)

class ServiceEventStore:
    def __init__(self, persistence_store: Optional[SQLitePersistenceStore] = None) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self.persistence_store = persistence_store
        self._events: Dict[str, List[ServiceEvent]] = {}
        self._sequences: Dict[str, int] = {}

    def append(self, event: ServiceEvent) -> int:
        with self._cond:
            req_id = event.request_id
            if req_id not in self._events:
                self._events[req_id] = []
                self._sequences[req_id] = 0

            next_seq = self._sequences[req_id] + 1
            if event.sequence != next_seq:
                import dataclasses
                event = dataclasses.replace(event, sequence=next_seq)

            self._sequences[req_id] = next_seq
            self._events[req_id].append(event)

            if self.persistence_store:
                try:
                    self.persistence_store.save_event(event)
                except Exception as ex:
                    pass
                    pass

            self._cond.notify_all()
            return next_seq

    def get_events(self, request_id: str) -> List[ServiceEvent]:
        with self._lock:
            evts = list(self._events.get(request_id, []))
            if not evts and self.persistence_store:
                evts = self.persistence_store.load_events(request_id)
                if evts:
                    self._events[request_id] = list(evts)
                    self._sequences[request_id] = max((e.sequence for e in evts), default=0)
            return evts

    def get_events_after(self, request_id: str, sequence: int) -> List[ServiceEvent]:
        with self._lock:
            all_evts = self.get_events(request_id)
            return [e for e in all_evts if e.sequence > sequence]

@dataclass
class OrchestratorConfig:
    max_concurrency: int = 2
    auto_verify: bool = True

class ProjectOrchestrator:
    def __init__(
        self,
        executor: TaskExecutor,
        verifier: VerificationEngine,
        config: Optional[OrchestratorConfig] = None,
    ) -> None:
        self.executor = executor
        self.verifier = verifier
        self.config = config or OrchestratorConfig()

    def run(
        self,
        project: Project,
        plan: Plan,
        task_commands: Optional[Dict[str, Any]] = None,
        verification_specs: Optional[Dict[str, VerificationSpec]] = None,
        cancellation_signal: Optional[CancellationSignal] = None,
    ) -> Dict[str, Any]:
        t_commands = task_commands or {}
        v_specs = verification_specs or {}

        task_results: Dict[str, TaskExecutionResult] = {}
        verif_results: Dict[str, VerificationResult] = {}

        completed: List[str] = []
        failed: List[str] = []

        for idx, tid in enumerate(plan.task_ids):
            if cancellation_signal and cancellation_signal.is_cancelled():
                break

            task = project.get_task(tid)
            if not task:
                continue

            task.set_status(TaskStatus.READY)
            cmd = (
                t_commands.get(tid) or
                t_commands.get(task.title) or
                t_commands.get(str(idx)) or
                t_commands.get(f"task_{idx}") or
                ["python", "-m", "pip", "--version"]
            )

            exec_res = self.executor.execute(project, task, cmd, cancellation_signal=cancellation_signal)
            task_results[tid] = exec_res

            # Check DAG dependencies
            deps_met = True
            for dep_id in task.dependencies:
                if dep_id not in completed:
                    deps_met = False
                    break

            if not deps_met:
                task.set_status(TaskStatus.BLOCKED)
                failed.append(tid)
                for remaining_tid in plan.task_ids[idx + 1:]:
                    r_task = project.get_task(remaining_tid)
                    if r_task and r_task.status in (TaskStatus.PENDING, TaskStatus.READY):
                        r_task.set_status(TaskStatus.BLOCKED)
                break

            # 1. Execution check
            if not exec_res.success:
                task.set_status(TaskStatus.FAILED)
                failed.append(tid)
                for remaining_tid in plan.task_ids[idx + 1:]:
                    r_task = project.get_task(remaining_tid)
                    if r_task and r_task.status in (TaskStatus.PENDING, TaskStatus.READY):
                        r_task.set_status(TaskStatus.BLOCKED)
                break

            # 2. Cancellation check after execution
            if cancellation_signal and cancellation_signal.is_cancelled():
                task.set_status(TaskStatus.CANCELLED)
                break

            # 3. Verification check
            v_spec = (
                v_specs.get(tid) or
                v_specs.get(task.title) or
                v_specs.get(str(idx)) or
                v_specs.get(f"task_{idx}")
            )

            if v_spec and self.config.auto_verify:
                vr = self.verifier.verify(project, task, spec=v_spec)
                verif_results[tid] = vr
                if not vr.passed:
                    task.set_status(TaskStatus.FAILED)
                    failed.append(tid)
                    for remaining_tid in plan.task_ids[idx + 1:]:
                        r_task = project.get_task(remaining_tid)
                        if r_task and r_task.status in (TaskStatus.PENDING, TaskStatus.READY):
                            r_task.set_status(TaskStatus.BLOCKED)
                    break

            # 4. Cancellation check before marking completed
            if cancellation_signal and cancellation_signal.is_cancelled():
                task.set_status(TaskStatus.CANCELLED)
                break

            task.set_status(TaskStatus.COMPLETED)
            completed.append(tid)

        status = ServiceStatus.COMPLETED if (len(failed) == 0 and len(completed) > 0) else ServiceStatus.FAILED
        if cancellation_signal and cancellation_signal.is_cancelled():
            status = ServiceStatus.CANCELLED

        return {
            "status": status,
            "completed_task_ids": completed,
            "failed_task_ids": failed,
            "task_results": task_results,
            "verification_results": verif_results,
        }

class ADAService:
    def __init__(self, persistence_store: Optional[SQLitePersistenceStore] = None) -> None:
        self.planner = Planner()
        self.executor = TaskExecutor()
        self.verifier = VerificationEngine()
        self.orchestrator = ProjectOrchestrator(self.executor, self.verifier)
        self.persistence_store = persistence_store

    def handle(self, request: ServiceRequest, event_sink: Optional[Any] = None, cancellation_signal: Optional[CancellationSignal] = None, **kwargs) -> ServiceResponse:
        return self.execute_request(request, event_sink=event_sink, cancellation_signal=cancellation_signal)

    def execute_request(
        self,
        request: ServiceRequest,
        event_sink: Optional[Any] = None,
        cancellation_signal: Optional[CancellationSignal] = None,
    ) -> ServiceResponse:
        start_t = time.monotonic()
        started_at = datetime.now(timezone.utc).isoformat()
        seq = 0

        def emit(etype, tid=None, payload=None):
            nonlocal seq
            if event_sink:
                seq += 1
                evt = ServiceEvent.create(request.request_id, seq, etype, project_id=project.project_id if 'project' in locals() else None, task_id=tid, payload=payload)
                if hasattr(event_sink, 'emit'):
                    event_sink.emit(evt)
                elif hasattr(event_sink, 'append'):
                    event_sink.append(evt)

        emit(ServiceEventType.REQUEST_ACCEPTED)

        project = Project(name=f"proj_{request.request_id}", workspace=request.workspace, project_id=request.project_id)
        if self.persistence_store:
            self.persistence_store.save_project(project)

        emit(ServiceEventType.PLANNING_STARTED)
        plan = self.planner.create_plan(project, request.objective)
        if self.persistence_store:
            self.persistence_store.save_plan(plan)
        emit(ServiceEventType.PLAN_CREATED, payload={"plan_id": plan.plan_id})

        t_commands = request.options.get("task_commands", {})
        v_specs = request.options.get("verification_specs", {})

        orch_res = self.orchestrator.run(
            project=project,
            plan=plan,
            task_commands=t_commands,
            verification_specs=v_specs,
            cancellation_signal=cancellation_signal,
        )

        for tid in orch_res["completed_task_ids"]:
            emit(ServiceEventType.TASK_COMPLETED, tid=tid)
        for tid in orch_res["failed_task_ids"]:
            emit(ServiceEventType.TASK_FAILED, tid=tid)

        final_status = orch_res["status"]
        if final_status == ServiceStatus.COMPLETED:
            emit(ServiceEventType.PROJECT_COMPLETED)
        elif final_status == ServiceStatus.CANCELLED:
            emit(ServiceEventType.REQUEST_CANCELLED)
        else:
            emit(ServiceEventType.REQUEST_FAILED)

        duration_ms = int((time.monotonic() - start_t) * 1000)
        finished_at = datetime.now(timezone.utc).isoformat()

        response = ServiceResponse(
            request_id=request.request_id,
            project_id=project.project_id,
            status=final_status,
            success=(final_status == ServiceStatus.COMPLETED),
            objective=request.objective,
            summary="Objective processing completed." if final_status == ServiceStatus.COMPLETED else "Objective execution failed or cancelled.",
            plan_id=plan.plan_id,
            task_results={k: v.to_dict() for k, v in orch_res["task_results"].items()},
            verification_results={k: v.to_dict() for k, v in orch_res["verification_results"].items()},
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
        )

        if self.persistence_store:
            self.persistence_store.save_project(project)

        return response

class ADAServiceRuntime:
    def __init__(self, persistence_store: Optional[SQLitePersistenceStore] = None, max_workers: int = 4, service: Optional[Any] = None) -> None:
        self.persistence_store = persistence_store or SQLitePersistenceStore()
        self.registry = ServiceRequestRegistry(self.persistence_store)
        self.event_store = ServiceEventStore(self.persistence_store)
        self.service = service or ADAService(self.persistence_store)
        self.pool = ThreadPoolExecutor(max_workers=max_workers)
        self.cancellation_signals: Dict[str, CancellationSignal] = {}

        # Recover interrupted requests from crash/shutdown
        self.persistence_store.recover_interrupted_requests()

    def submit(self, request: ServiceRequest) -> str:
        self.registry.register(request)
        sig = CancellationSignal()
        self.cancellation_signals[request.request_id] = sig
        self.pool.submit(self._run_request, request, sig)
        return request.request_id

    def _run_request(self, request: ServiceRequest, sig: CancellationSignal) -> None:
        try:
            self.registry.update_status(request.request_id, ServiceStatus.RUNNING)
            resp = self.service.handle(request, event_sink=self.event_store, cancellation_signal=sig)
            self.registry.set_response(resp)
        except Exception as ex:
            fail_resp = ServiceResponse(
                request_id=request.request_id,
                project_id="",
                status=ServiceStatus.FAILED,
                success=False,
                objective=request.objective,
                summary=f"Runtime error: {ex}",
                errors=[{"code": "ERR_RUNTIME_EXCEPTION", "message": str(ex)}],
            )
            self.registry.set_response(fail_resp)

    def get_status(self, request_id: str) -> Optional[ServiceStatus]:
        return self.registry.get_status(request_id)

    def get_result(self, request_id: str) -> Optional[ServiceResponse]:
        return self.registry.get_response(request_id)

    def get_events(self, request_id: str, after_sequence: Optional[int] = None) -> List[ServiceEvent]:
        if after_sequence is not None:
            return self.event_store.get_events_after(request_id, after_sequence)
        return self.event_store.get_events(request_id)

    def is_cancellation_requested(self, request_id: str) -> bool:
        return self.registry.is_cancellation_requested(request_id) if hasattr(self.registry, 'is_cancellation_requested') else False

    def get_owner(self, request_id: str) -> Optional[str]:
        req = self.registry.get_request(request_id) if hasattr(self.registry, "get_request") else None
        if not req and self.persistence_store:
            req = self.persistence_store.load_request(request_id)
        return req.owner_principal_id if req else None

    def cancel(self, request_id: str) -> Dict[str, Any]:
        req_status = self.get_status(request_id)
        if not req_status:
            return {"request_id": request_id, "cancelled": False, "reason": "Request not found"}

        self.registry.request_cancellation(request_id)
        sig = self.cancellation_signals.get(request_id)
        if sig:
            sig.cancel()

        self.registry.update_status(request_id, ServiceStatus.CANCELLED)
        return {"request_id": request_id, "cancelled": True, "status": "CANCELLED"}

    def shutdown(self, wait: bool = True) -> None:
        self.pool.shutdown(wait=wait)






