"""
Service Request Registry (Phase 12.2 / 12.2.1)
Thread-safe in-memory registry for ServiceRequest objects, status tracking, and cancellation intent.
"""

import threading
import time
import dataclasses
from typing import Dict, Any, Optional, Tuple, List
from ada.service.contract import ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.cancellation import CancellationSignal

class ServiceRequestRegistry:
    """
    In-memory registry managing active and historical ServiceRequests.
    Thread-safe via RLock.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._requests: Dict[str, ServiceRequest] = {}
        self._statuses: Dict[str, ServiceStatus] = {}
        self._results: Dict[str, ServiceResponse] = {}
        self._futures: Dict[str, Any] = {}
        self._cancellation_requested: Dict[str, bool] = {}
        self._created_at: Dict[str, str] = {}
        self._updated_at: Dict[str, str] = {}
        self._owners: Dict[str, str] = {}
        self._cancellation_signals: Dict[str, CancellationSignal] = {}

    def register(self, request: ServiceRequest, owner_principal_id: Optional[str] = None) -> Tuple[bool, ServiceRequest]:
        """
        Registers a new ServiceRequest.
        Idempotent: If request_id already exists, returns (False, existing_request).
        If new, returns (True, registered_request).
        """
        with self._lock:
            if not request.request_id:
                request.__post_init__()

            req_id = request.request_id
            if req_id in self._requests:
                return False, self._requests[req_id]

            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self._requests[req_id] = request
            self._statuses[req_id] = ServiceStatus.ACCEPTED
            self._cancellation_requested[req_id] = False
            self._created_at[req_id] = now
            self._updated_at[req_id] = now
            owner_id = owner_principal_id or getattr(request, 'owner_principal_id', None)
            if owner_id:
                self._owners[req_id] = str(owner_id)
            return True, request

    def get_request(self, request_id: str) -> Optional[ServiceRequest]:
        """Retrieves a ServiceRequest by ID."""
        with self._lock:
            return self._requests.get(request_id)

    def get_status(self, request_id: str) -> Optional[ServiceStatus]:
        """Retrieves current ServiceStatus for a request_id."""
        with self._lock:
            return self._statuses.get(request_id)

    def update_status(self, request_id: str, status: ServiceStatus) -> bool:
        """Updates ServiceStatus for a request_id."""
        with self._lock:
            if request_id not in self._requests:
                return False
            self._statuses[request_id] = status
            self._updated_at[request_id] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            return True

    def set_result(self, request_id: str, response: ServiceResponse) -> bool:
        """Associates a final ServiceResponse with request_id."""
        with self._lock:
            if request_id not in self._requests:
                return False

            # Phase 12.2.1: If cancellation was requested, finalize status as CANCELLED using dataclasses.replace
            if self._cancellation_requested.get(request_id, False) or response.status == ServiceStatus.CANCELLED:
                meta = dict(response.metadata or {})
                meta["cancellation_requested"] = True
                response = dataclasses.replace(
                    response,
                    status=ServiceStatus.CANCELLED,
                    success=False,
                    metadata=meta
                )

            self._results[request_id] = response
            self._statuses[request_id] = response.status
            self._updated_at[request_id] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            return True

    def get_result(self, request_id: str) -> Optional[ServiceResponse]:
        """Retrieves final ServiceResponse for a request_id if available."""
        with self._lock:
            return self._results.get(request_id)

    def set_future(self, request_id: str, future: Any) -> None:
        """Associates execution Future with request_id."""
        with self._lock:
            self._futures[request_id] = future

    def get_cancellation_signal(self, request_id: str) -> CancellationSignal:
        """Retrieves or creates the thread-safe CancellationSignal for a request_id."""
        with self._lock:
            if request_id not in self._cancellation_signals:
                self._cancellation_signals[request_id] = CancellationSignal()
            return self._cancellation_signals[request_id]

    def request_cancellation(self, request_id: str) -> bool:
        """Flags cancellation request for a request_id."""
        with self._lock:
            if request_id not in self._requests:
                return False
            self._cancellation_requested[request_id] = True
            self.get_cancellation_signal(request_id).request()
            return True

    def is_cancellation_requested(self, request_id: str) -> bool:
        """Checks if cancellation was requested for request_id."""
        with self._lock:
            return self._cancellation_requested.get(request_id, False)

    def list_requests(self) -> List[str]:
        """Lists all registered request IDs."""
        with self._lock:
            return list(self._requests.keys())

    def get_owner(self, request_id: str) -> Optional[str]:
        """Retrieves owner_principal_id for a request_id if available."""
        with self._lock:
            return self._owners.get(request_id)
