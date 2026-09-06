"""
ADA Service Runtime (Phase 12.2 / 12.2.1)
Managed runtime layer controlling execution lifecycle, idempotency, event routing, and cancellation integrity.
"""

import threading
import logging
import dataclasses
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Dict, Any, List

from ada.service.contract import (
    ServiceRequest,
    ServiceResponse,
    ServiceStatus,
)
from ada.service.service import ADAService
from ada.service.events import ServiceEvent, ServiceEventType
from ada.service.errors import ServiceError, ServiceErrorCategory
from ada.service.registry import ServiceRequestRegistry
from ada.persistence import SQLitePersistenceStore, PersistenceStore
from ada.service.event_store import ServiceEventStore, RuntimeEventSink

logger = logging.getLogger(__name__)

class ADAServiceRuntime:
    """
    Managed Application Runtime for ADA.
    Provides submit(), get_status(), get_events(), get_result(), and cancel() APIs.
    """

    def __init__(
        self,
        service: Optional[ADAService] = None,
        registry: Optional[ServiceRequestRegistry] = None,
        event_store: Optional[ServiceEventStore] = None,
        max_workers: int = 4,
        persistence_store: Optional[Any] = None,
        db_path: Optional[str] = None,
    ) -> None:
        if persistence_store is not None:
            self._persistence_store = persistence_store
        elif db_path is not None:
            self._persistence_store = SQLitePersistenceStore(db_path)
        else:
            self._persistence_store = None

        if self._persistence_store:
            try:
                self._persistence_store.recover_interrupted_requests()
            except Exception as ex:
                logging.warning(f"Persistence recovery warning: {ex}")

        self._event_store = event_store or ServiceEventStore(persistence_store=self._persistence_store)
        self._event_sink = RuntimeEventSink(self._event_store)
        self._registry = registry or ServiceRequestRegistry(persistence_store=self._persistence_store)
        self._service = service or ADAService(default_sink=self._event_sink, persistence_store=self._persistence_store)
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ada_runtime_worker")
        self._lock = threading.RLock()

    def submit(
        self,
        request: ServiceRequest,
        task_commands: Optional[Dict[str, Any]] = None,
        verification_specs: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Submits a ServiceRequest for processing.
        Idempotent: If request_id already exists, does NOT trigger duplicate execution.
        Returns request_id.
        """
        if not isinstance(request, ServiceRequest):
            raise ValueError("request must be an instance of ServiceRequest")

        if not request.request_id:
            request.__post_init__()

        is_new, registered_req = self._registry.register(request)

        if not is_new:
            logger.info(f"Duplicate request submission detected for request_id '{request.request_id}'. Returning existing ID.")
            return registered_req.request_id

        req_id = registered_req.request_id
        sink = RuntimeEventSink(self._event_store)

        def _worker() -> None:
            # Check if cancelled before worker started
            if self._registry.is_cancellation_requested(req_id):
                cancel_resp = ServiceResponse(
                    request_id=req_id,
                    project_id="",
                    status=ServiceStatus.CANCELLED,
                    success=False,
                    objective=registered_req.objective,
                    summary="Execution cancelled before worker thread started.",
                    metadata={"cancellation_requested": True},
                )
                self._registry.set_result(req_id, cancel_resp)
                existing_events = self._event_store.get_events(req_id)
                cancel_evt = ServiceEvent.create(
                    request_id=req_id,
                    sequence=len(existing_events) + 1,
                    event_type=ServiceEventType.REQUEST_CANCELLED,
                    payload={"reason": "Execution cancelled before worker thread started."},
                )
                sink.emit(cancel_evt)
                return

            try:
                self._registry.update_status(req_id, ServiceStatus.RUNNING)
                response = self._service.handle(
                    request=registered_req,
                    event_sink=sink,
                    task_commands=task_commands,
                    verification_specs=verification_specs,
                )

                # Check if cancellation was requested while running
                if self._registry.is_cancellation_requested(req_id):
                    meta = dict(response.metadata or {})
                    meta["cancellation_requested"] = True
                    response = dataclasses.replace(
                        response,
                        status=ServiceStatus.CANCELLED,
                        success=False,
                        metadata=meta
                    )

                self._registry.set_result(req_id, response)

                if response.status == ServiceStatus.CANCELLED:
                    existing_events = self._event_store.get_events(req_id)
                    cancel_evt = ServiceEvent.create(
                        request_id=req_id,
                        sequence=len(existing_events) + 1,
                        event_type=ServiceEventType.REQUEST_CANCELLED,
                        payload={"reason": "Execution finalized as CANCELLED after cancellation request."},
                    )
                    sink.emit(cancel_evt)

            except Exception as ex:
                if self._registry.is_cancellation_requested(req_id):
                    err_resp = ServiceResponse(
                        request_id=req_id,
                        project_id="",
                        status=ServiceStatus.CANCELLED,
                        success=False,
                        objective=registered_req.objective,
                        summary=f"Execution cancelled during runtime error: {ex}",
                        metadata={"cancellation_requested": True},
                    )
                    self._registry.set_result(req_id, err_resp)
                    existing_events = self._event_store.get_events(req_id)
                    cancel_evt = ServiceEvent.create(
                        request_id=req_id,
                        sequence=len(existing_events) + 1,
                        event_type=ServiceEventType.REQUEST_CANCELLED,
                        payload={"reason": f"Execution cancelled during runtime error: {ex}"},
                    )
                    sink.emit(cancel_evt)
                else:
                    err_resp = ServiceResponse(
                        request_id=req_id,
                        project_id="",
                        status=ServiceStatus.FAILED,
                        success=False,
                        objective=registered_req.objective,
                        summary=f"Runtime error during execution: {ex}",
                        errors=[
                            ServiceError(
                                code="ERR_RUNTIME_EXECUTION",
                                message=str(ex),
                                category=ServiceErrorCategory.INTERNAL,
                                request_id=req_id,
                            ).to_dict()
                        ],
                    )
                    self._registry.set_result(req_id, err_resp)

        future = self._pool.submit(_worker)
        self._registry.set_future(req_id, future)
        return req_id

    def get_status(self, request_id: str) -> Optional[ServiceStatus]:
        """Gets current ServiceStatus for a request_id."""
        return self._registry.get_status(request_id)

    def is_cancellation_requested(self, request_id: str) -> bool:
        """Checks if cancellation was requested for a request_id."""
        return self._registry.is_cancellation_requested(request_id)

    def get_events(self, request_id: str, after_sequence: Optional[int] = None) -> List[ServiceEvent]:
        """
        Retrieves emitted events for request_id.
        If after_sequence is provided, filters to sequence > after_sequence.
        """
        if after_sequence is not None:
            return self._event_store.get_events_after(request_id, after_sequence)
        return self._event_store.get_events(request_id)

    def get_result(self, request_id: str) -> Optional[ServiceResponse]:
        """Retrieves final ServiceResponse for request_id, or None if still running/invalid."""
        return self._registry.get_result(request_id)

    def cancel(self, request_id: str) -> Dict[str, Any]:
        """
        Registers cancellation request for a given request_id.
        Phase 12.2.1 Integrity:
        - If ACCEPTED (pending before worker starts), transitions immediately to CANCELLED and emits REQUEST_CANCELLED.
        - If active (PLANNING, RUNNING, VERIFYING), sets cancellation_requested=True and emits REQUEST_CANCEL_REQUESTED.
          Does NOT transition status immediately to CANCELLED while worker process is active.
        - If already terminal (COMPLETED, FAILED, CANCELLED, BLOCKED), returns cancelled=False without changing state.
        """
        status = self._registry.get_status(request_id)
        if not status:
            return {
                "request_id": request_id,
                "cancelled": False,
                "reason": f"Request '{request_id}' not found.",
            }

        if status in (ServiceStatus.COMPLETED, ServiceStatus.FAILED, ServiceStatus.CANCELLED, ServiceStatus.BLOCKED):
            return {
                "request_id": request_id,
                "cancelled": False,
                "reason": f"Request '{request_id}' is already terminal (status={status.value}).",
            }

        is_first_cancel_req = not self._registry.is_cancellation_requested(request_id)
        self._registry.request_cancellation(request_id)

        sink = RuntimeEventSink(self._event_store)
        existing_events = self._event_store.get_events(request_id)
        seq = len(existing_events) + 1

        if status == ServiceStatus.ACCEPTED:
            # Pending request: transition immediately to CANCELLED before worker starts
            self._registry.update_status(request_id, ServiceStatus.CANCELLED)
            req_obj = self._registry.get_request(request_id)
            cancel_resp = ServiceResponse(
                request_id=request_id,
                project_id="",
                status=ServiceStatus.CANCELLED,
                success=False,
                objective=req_obj.objective if req_obj else "",
                summary="Request cancelled while in ACCEPTED status.",
                metadata={"cancellation_requested": True},
            )
            self._registry.set_result(request_id, cancel_resp)

            cancel_evt = ServiceEvent.create(
                request_id=request_id,
                sequence=seq,
                event_type=ServiceEventType.REQUEST_CANCELLED,
                payload={"reason": "Cancellation requested while request was ACCEPTED."},
            )
            sink.emit(cancel_evt)

            return {
                "request_id": request_id,
                "cancelled": True,
                "status": ServiceStatus.CANCELLED.value,
                "cancellation_requested": True,
                "note": "Request cancelled immediately prior to execution.",
            }

        # Active execution (PLANNING, RUNNING, VERIFYING)
        if is_first_cancel_req:
            cancel_req_evt = ServiceEvent.create(
                request_id=request_id,
                sequence=seq,
                event_type=ServiceEventType.REQUEST_CANCEL_REQUESTED,
                payload={"reason": "Cancellation requested via ADAServiceRuntime.cancel()"},
            )
            sink.emit(cancel_req_evt)

        return {
            "request_id": request_id,
            "cancelled": True,
            "status": status.value,
            "cancellation_requested": True,
            "note": "Cancellation intent registered. Status remains active until worker completes.",
        }

    def shutdown(self, wait: bool = True) -> None:
        """Shuts down the internal ThreadPoolExecutor."""
        self._pool.shutdown(wait=wait)


    def get_owner(self, request_id: str) -> Optional[str]:
        """Retrieves owner principal ID for request_id from registry."""
        return self._registry.get_owner(request_id)
