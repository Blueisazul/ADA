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
    In-memory registry managing active and historical ServiceRequests,
    backed optionally by durable PersistenceStore.
    Thread-safe via RLock.
    """

    def __init__(self, persistence_store: Optional[Any] = None) -> None:
        self._lock = threading.RLock()
        self.persistence_store = persistence_store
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

            # Check persistence store if not in memory
            if self.persistence_store:
                existing = self.persistence_store.load_request(req_id)
                if existing:
                    self._requests[req_id] = existing
                    st = self.persistence_store.load_response(req_id)
                    if st:
                        self._results[req_id] = st
                        self._statuses[req_id] = st.status
                    return False, existing

            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self._requests[req_id] = request
            self._statuses[req_id] = ServiceStatus.ACCEPTED
            self._cancellation_requested[req_id] = False
            self._created_at[req_id] = now
            self._updated_at[req_id] = now
            owner_id = owner_principal_id or getattr(request, 'owner_principal_id', None)
            if owner_id:
                self._owners[req_id] = str(owner_id)

            if self.persistence_store:
                try:
                    self.persistence_store.save_request(request, owner_principal_id=owner_id)
                except Exception:
                    pass

            return True, request

    def get_request(self, request_id: str) -> Optional[ServiceRequest]:
        """Retrieves a ServiceRequest by ID."""
        with self._lock:
            if request_id in self._requests:
                return self._requests[request_id]
            if self.persistence_store:
                req = self.persistence_store.load_request(request_id)
                if req:
                    self._requests[request_id] = req
                    return req
            return None

    def get_status(self, request_id: str) -> Optional[ServiceStatus]:
        """Retrieves current ServiceStatus for a request_id."""
        with self._lock:
            if request_id in self._statuses:
                return self._statuses[request_id]
            if self.persistence_store:
                res = self.persistence_store.load_response(request_id)
                if res:
                    self._statuses[request_id] = res.status
                    self._results[request_id] = res
                    return res.status
                req = self.persistence_store.load_request(request_id)
                if req:
                    self._statuses[request_id] = ServiceStatus.ACCEPTED
                    return ServiceStatus.ACCEPTED
            return None

    def update_status(self, request_id: str, status: ServiceStatus) -> bool:
        """Updates ServiceStatus for a request_id."""
        with self._lock:
            if request_id not in self._requests and not (self.persistence_store and self.persistence_store.load_request(request_id)):
                return False
            self._statuses[request_id] = status
            self._updated_at[request_id] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            if self.persistence_store:
                try:
                    self.persistence_store.update_request_status(
                        request_id, status, cancellation_requested=self._cancellation_requested.get(request_id, False)
                    )
                except Exception:
                    pass
            return True

    def set_response(self, response: ServiceResponse) -> bool:
        return self.set_result(response.request_id, response)

    def get_response(self, request_id: str) -> Optional[ServiceResponse]:
        return self.get_result(request_id)

    def set_result(self, request_id: str, response: ServiceResponse) -> bool:
        """Associates a final ServiceResponse with request_id."""
        with self._lock:
            if request_id not in self._requests and not (self.persistence_store and self.persistence_store.load_request(request_id)):
                return False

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

            if self.persistence_store:
                try:
                    self.persistence_store.save_response(response)
                    self.persistence_store.update_request_status(
                        request_id, response.status, cancellation_requested=self._cancellation_requested.get(request_id, False)
                    )
                except Exception:
                    pass

            return True

    def get_result(self, request_id: str) -> Optional[ServiceResponse]:
        """Retrieves final ServiceResponse for a request_id if available."""
        with self._lock:
            if request_id in self._results:
                return self._results[request_id]
            if self.persistence_store:
                res = self.persistence_store.load_response(request_id)
                if res:
                    self._results[request_id] = res
                    self._statuses[request_id] = res.status
                    return res
            return None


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
