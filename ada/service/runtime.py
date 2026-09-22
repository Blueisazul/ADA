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
from ada.executor import TaskExecutor, TaskExecutionResult
from ada.core.cancellation import CancellationSignal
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

from enum import Enum


class OrchestrationStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"


@dataclass
class OrchestrationResult:
    project_id: str = ""
    plan_id: str = ""
    status: OrchestrationStatus = OrchestrationStatus.COMPLETED
    started_at: str = ""
    finished_at: str = ""
    duration_ms: int = 0
    task_results: Dict[str, Any] = field(default_factory=dict)
    verification_results: Dict[str, Any] = field(default_factory=dict)
    completed_task_ids: List[str] = field(default_factory=list)
    failed_task_ids: List[str] = field(default_factory=list)
    blocked_task_ids: List[str] = field(default_factory=list)
    cancelled_task_ids: List[str] = field(default_factory=list)
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __getitem__(self, item: str) -> Any:
        if hasattr(self, item):
            return getattr(self, item)
        raise KeyError(item)

    def get(self, item: str, default: Any = None) -> Any:
        return getattr(self, item, default)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "project_id": self.project_id,
            "plan_id": self.plan_id,
            "status": self.status.value if isinstance(self.status, Enum) else str(self.status),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
            "task_results": {k: v.to_dict() if hasattr(v, "to_dict") else v for k, v in self.task_results.items()},
            "verification_results": {k: v.to_dict() if hasattr(v, "to_dict") else v for k, v in self.verification_results.items()},
            "completed_task_ids": self.completed_task_ids,
            "failed_task_ids": self.failed_task_ids,
            "blocked_task_ids": self.blocked_task_ids,
            "cancelled_task_ids": self.cancelled_task_ids,
            "error": self.error,
            "metadata": self.metadata,
        }


@dataclass
class OrchestratorConfig:
    max_concurrency: int = 2
    fail_fast: bool = True
    auto_verify: bool = True

def _set_task_status(task: Any, target_status_str: str) -> None:
    if hasattr(task, "_status"):
        st_cls = type(task._status)
        task._status = st_cls.from_str(target_status_str) if hasattr(st_cls, "from_str") else getattr(TaskStatus, target_status_str)
    else:
        task.set_status(getattr(TaskStatus, target_status_str))

def _is_task_pending_or_ready(task: Any) -> bool:
    val = task.status.value if isinstance(task.status, Enum) else str(task.status)
    return val.upper() in ("PENDING", "READY")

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
    ) -> OrchestrationResult:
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

            _set_task_status(task, "READY")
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
                _set_task_status(task, "BLOCKED")
                failed.append(tid)
                for remaining_tid in plan.task_ids[idx + 1:]:
                    r_task = project.get_task(remaining_tid)
                    if r_task and _is_task_pending_or_ready(r_task):
                        _set_task_status(r_task, "BLOCKED")
                break

            # 1. Execution check
            if not exec_res.success:
                _set_task_status(task, "FAILED")
                failed.append(tid)
                for remaining_tid in plan.task_ids[idx + 1:]:
                    r_task = project.get_task(remaining_tid)
                    if r_task and _is_task_pending_or_ready(r_task):
                        _set_task_status(r_task, "BLOCKED")
                break

            # 2. Cancellation check after execution
            if cancellation_signal and cancellation_signal.is_cancelled():
                _set_task_status(task, "CANCELLED")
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
                    _set_task_status(task, "FAILED")
                    failed.append(tid)
                    for remaining_tid in plan.task_ids[idx + 1:]:
                        r_task = project.get_task(remaining_tid)
                        if r_task and _is_task_pending_or_ready(r_task):
                            _set_task_status(r_task, "BLOCKED")
                    break

            # 4. Cancellation check before marking completed
            if cancellation_signal and cancellation_signal.is_cancelled():
                _set_task_status(task, "CANCELLED")
                break

            _set_task_status(task, "COMPLETED")
            completed.append(tid)

        if cancellation_signal and cancellation_signal.is_cancelled():
            final_status = OrchestrationStatus.CANCELLED
        elif len(failed) == 0 and len(completed) > 0:
            final_status = OrchestrationStatus.COMPLETED
        else:
            final_status = OrchestrationStatus.FAILED

        return OrchestrationResult(
            project_id=project.project_id,
            plan_id=plan.plan_id,
            status=final_status,
            task_results=task_results,
            verification_results=verif_results,
            completed_task_ids=completed,
            failed_task_ids=failed,
        )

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






