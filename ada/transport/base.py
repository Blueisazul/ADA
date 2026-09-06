"""
ADA Transport Layer Base Abstractions
Defines generic TransportRequest, TransportResponse, and TransportAdapter.
"""

from dataclasses import dataclass, field
from typing import Dict, Any, Optional, List, Union
from ada.service.runtime import ADAServiceRuntime
from ada.service.contract import ServiceRequest, ServiceResponse, ServiceStatus
from ada.transport.errors import TransportError, TransportErrorCode
from ada.transport.serialization import (
    parse_json_body,
    serialize_to_json,
    transport_request_to_service_request,
)

@dataclass
class TransportRequest:
    """Generic Transport Request container."""
    method: str
    path: str
    headers: Dict[str, str] = field(default_factory=dict)
    query_params: Dict[str, str] = field(default_factory=dict)
    body: Union[Dict[str, Any], str, bytes] = field(default_factory=dict)
    client_id: Optional[str] = None

@dataclass
class TransportResponse:
    """Generic Transport Response container."""
    status_code: int
    headers: Dict[str, str] = field(default_factory=dict)
    body: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status_code": self.status_code,
            "headers": self.headers,
            "body": self.body,
        }

class TransportAdapter:
    """
    Framework-agnostic Transport Adapter.
    Translates transport requests into ADAServiceRuntime operations.
    """

    def __init__(self, runtime: ADAServiceRuntime) -> None:
        if not isinstance(runtime, ADAServiceRuntime):
            raise TypeError("runtime must be an instance of ADAServiceRuntime")
        self._runtime = runtime

    @property
    def runtime(self) -> ADAServiceRuntime:
        return self._runtime

    def handle_submit(self, request_payload: Dict[str, Any]) -> TransportResponse:
        """
        Handles POST /requests submission.
        Converts payload to ServiceRequest and submits to Runtime.
        Returns HTTP 202 Accepted.
        """
        try:
            service_req = transport_request_to_service_request(request_payload)
            req_id = self._runtime.submit(service_req)
            status = self._runtime.get_status(req_id)
            body = {
                "request_id": req_id,
                "status": status.value if status else ServiceStatus.ACCEPTED.value,
                "href": f"/requests/{req_id}",
                "message": "Request accepted for asynchronous processing.",
            }
            return TransportResponse(
                status_code=202,
                headers={"Content-Type": "application/json", "Location": f"/requests/{req_id}"},
                body=body,
            )
        except ValueError as ex:
            raise TransportError(
                code=TransportErrorCode.INVALID_REQUEST,
                message=str(ex),
                status_code=400,
            )

    def handle_get_status(self, request_id: str) -> TransportResponse:
        """Handles GET /requests/{request_id}."""
        if not request_id:
            raise TransportError(
                code=TransportErrorCode.INVALID_REQUEST,
                message="request_id parameter is required.",
                status_code=400,
            )

        status = self._runtime.get_status(request_id)
        if status is None:
            raise TransportError(
                code=TransportErrorCode.REQUEST_NOT_FOUND,
                message=f"Request '{request_id}' not found.",
                status_code=404,
            )

        is_cancel_req = self._runtime.is_cancellation_requested(request_id)
        body = {
            "request_id": request_id,
            "status": status.value,
            "cancellation_requested": is_cancel_req,
        }
        return TransportResponse(
            status_code=200,
            headers={"Content-Type": "application/json"},
            body=body,
        )

    def handle_get_events(self, request_id: str, after_sequence: Optional[int] = None) -> TransportResponse:
        """Handles GET /requests/{request_id}/events."""
        status = self._runtime.get_status(request_id)
        if status is None:
            raise TransportError(
                code=TransportErrorCode.REQUEST_NOT_FOUND,
                message=f"Request '{request_id}' not found.",
                status_code=404,
            )

        events = self._runtime.get_events(request_id, after_sequence=after_sequence)
        body = {
            "request_id": request_id,
            "count": len(events),
            "events": [e.to_dict() for e in events],
        }
        return TransportResponse(
            status_code=200,
            headers={"Content-Type": "application/json"},
            body=body,
        )

    def handle_get_result(self, request_id: str) -> TransportResponse:
        """Handles GET /requests/{request_id}/result."""
        status = self._runtime.get_status(request_id)
        if status is None:
            raise TransportError(
                code=TransportErrorCode.REQUEST_NOT_FOUND,
                message=f"Request '{request_id}' not found.",
                status_code=404,
            )

        result = self._runtime.get_result(request_id)
        if result is None:
            body = {
                "request_id": request_id,
                "status": status.value,
                "result": None,
                "message": "Execution is still active in runtime.",
            }
            return TransportResponse(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=body,
            )

        body = {
            "request_id": request_id,
            "status": result.status.value,
            "result": result.to_dict(),
        }
        return TransportResponse(
            status_code=200,
            headers={"Content-Type": "application/json"},
            body=body,
        )

    def handle_cancel(self, request_id: str) -> TransportResponse:
        """Handles POST /requests/{request_id}/cancel."""
        status = self._runtime.get_status(request_id)
        if status is None:
            raise TransportError(
                code=TransportErrorCode.REQUEST_NOT_FOUND,
                message=f"Request '{request_id}' not found.",
                status_code=404,
            )

        cancel_res = self._runtime.cancel(request_id)
        return TransportResponse(
            status_code=200,
            headers={"Content-Type": "application/json"},
            body=cancel_res,
        )

    def shutdown(self, wait: bool = True) -> None:
        """Triggers Runtime shutdown."""
        self._runtime.shutdown(wait=wait)
