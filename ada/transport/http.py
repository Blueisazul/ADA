"""
ADA Transport Layer HTTP Adapter (Phase 12.5)
Implements HTTP endpoints mapping directly to ADAServiceRuntime operations.
Provides FastAPI app builder alongside framework-agnostic WSGI/SSE streaming.
Integrates Authentication & Authorization boundaries and Audit logging.
"""

from typing import Dict, Any, Optional, List, Callable
from ada.service.runtime import ADAServiceRuntime
from ada.service.contract import ServiceRequest
from ada.transport.base import TransportAdapter, TransportResponse
from ada.transport.errors import TransportError, TransportErrorCode
from ada.transport.serialization import parse_json_body, serialize_to_json
from ada.transport.stream import EventStreamGenerator
from ada.security.auth import (
    AuthenticationProvider,
    DevelopmentAuthenticationProvider,
    AuthenticationStatus,
    Principal,
)
from ada.security.authorization import (
    AuthorizationPolicy,
    Action,
    Resource,
    AuthorizationDecisionCode,
)
from ada.tools.audit import AuditLog
from pathlib import Path

class HTTPTransportAdapter(TransportAdapter):
    """
    HTTP Transport Adapter routing RESTful endpoints to ADAServiceRuntime.
    Protected by Authentication and Authorization boundaries.
    Endpoints:
      POST /requests
      GET  /requests/{request_id}
      GET  /requests/{request_id}/events
      GET  /requests/{request_id}/events/stream
      GET  /requests/{request_id}/result
      POST /requests/{request_id}/cancel
    """

    def __init__(
        self,
        runtime: ADAServiceRuntime,
        auth_provider: Optional[AuthenticationProvider] = None,
        authz_policy: Optional[AuthorizationPolicy] = None,
        audit_log: Optional[AuditLog] = None,
    ) -> None:
        super().__init__(runtime)
        self.auth_provider = auth_provider or DevelopmentAuthenticationProvider()
        self.authz_policy = authz_policy or AuthorizationPolicy()
        self.audit_log = audit_log

    def route_request(
        self,
        method: str,
        path: str,
        body: Any = None,
        query_params: Optional[Dict[str, str]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> TransportResponse:
        """Routes HTTP method and path to appropriate TransportAdapter handler with auth & authz checks."""
        method = method.upper().strip()
        path = path.strip()
        query_params = dict(query_params) if query_params else {}
        headers = dict(headers) if headers else {}

        if "?" in path:
            from urllib.parse import parse_qs
            path, query_str = path.split("?", 1)
            parsed_qs = parse_qs(query_str)
            for k, v in parsed_qs.items():
                if k not in query_params and v:
                    query_params[k] = v[0]

        try:
            # 1. Extract credentials
            credentials = {}
            auth_header = headers.get("Authorization") or headers.get("authorization")
            dev_token = headers.get("X-Dev-Token") or headers.get("x-dev-token")
            param_token = query_params.get("token")

            if auth_header:
                credentials["authorization"] = auth_header
            elif dev_token:
                credentials["token"] = dev_token
            elif param_token:
                credentials["token"] = param_token

            # 2. Authenticate
            auth_result = self.auth_provider.authenticate(credentials)
            if auth_result.status != AuthenticationStatus.AUTHENTICATED:
                if self.audit_log:
                    self.audit_log.record_event(
                        "AUTHENTICATION_FAILURE",
                        f"Authentication failed: {auth_result.reason}",
                        {"method": method, "path": path, "status": auth_result.status.value},
                    )
                return TransportResponse(
                    status_code=401,
                    headers={"Content-Type": "application/json"},
                    body={"error": {"code": "UNAUTHORIZED", "message": "Authentication required"}},
                )

            principal = auth_result.principal

            # 3. Route & Authorize based on endpoint
            if method == "POST" and path in ("/requests", "/requests/"):
                payload = parse_json_body(body) if not isinstance(body, dict) else body
                
                # Check authorization for REQUEST_CREATE
                decision = self.authz_policy.authorize(
                    principal=principal,
                    action=Action.REQUEST_CREATE,
                    resource=Resource.REQUEST,
                )
                if not decision.allowed:
                    if self.audit_log:
                        self.audit_log.record_event(
                            "AUTHORIZATION_DENIED",
                            f"Authorization denied for REQUEST_CREATE: {decision.reason}",
                            {"principal_id": principal.principal_id},
                        )
                    return TransportResponse(
                        status_code=403,
                        headers={"Content-Type": "application/json"},
                        body={"error": {"code": "FORBIDDEN", "message": decision.reason}},
                    )

                # Automatically associate owner_principal_id from authenticated principal
                if isinstance(payload, dict):
                    payload["owner_principal_id"] = principal.principal_id

                return self.handle_submit(payload, principal=principal)

            parts = [p for p in path.split("/") if p]
            if len(parts) >= 2 and parts[0] == "requests":
                req_id = parts[1]
                resource_owner_id = self._runtime.get_owner(req_id)

                if len(parts) == 2:
                    if method == "GET":
                        decision = self.authz_policy.authorize(
                            principal=principal,
                            action=Action.REQUEST_READ,
                            resource=Resource.REQUEST,
                            resource_owner_id=resource_owner_id,
                        )
                        if not decision.allowed:
                            if self.audit_log:
                                self.audit_log.record_event(
                                    "AUTHORIZATION_DENIED",
                                    f"Authorization denied for REQUEST_READ: {decision.reason}",
                                    {"principal_id": principal.principal_id, "request_id": req_id},
                                )
                            # 404 to prevent IDOR request enumeration
                            return TransportResponse(
                                status_code=404,
                                headers={"Content-Type": "application/json"},
                                body={"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}},
                            )
                        return self.handle_get_status(req_id)

                    elif method == "POST":
                        if query_params.get("action") == "cancel":
                            decision = self.authz_policy.authorize(
                                principal=principal,
                                action=Action.REQUEST_CANCEL,
                                resource=Resource.REQUEST,
                                resource_owner_id=resource_owner_id,
                            )
                            if not decision.allowed:
                                return TransportResponse(
                                    status_code=404,
                                    headers={"Content-Type": "application/json"},
                                    body={"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}},
                                )
                            return self.handle_cancel(req_id)
                        raise TransportError(
                            code=TransportErrorCode.METHOD_NOT_ALLOWED,
                            message=f"Method '{method}' not allowed for path '{path}'. Use POST /requests/{req_id}/cancel.",
                            status_code=405,
                        )

                if len(parts) == 3:
                    sub_resource = parts[2]
                    if sub_resource == "events" and method == "GET":
                        decision = self.authz_policy.authorize(
                            principal=principal,
                            action=Action.REQUEST_EVENTS_READ,
                            resource=Resource.EVENTS,
                            resource_owner_id=resource_owner_id,
                        )
                        if not decision.allowed:
                            return TransportResponse(
                                status_code=404,
                                headers={"Content-Type": "application/json"},
                                body={"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}},
                            )
                        after_seq_str = query_params.get("after_sequence")
                        after_seq = int(after_seq_str) if after_seq_str and after_seq_str.isdigit() else None
                        return self.handle_get_events(req_id, after_sequence=after_seq)

                    if sub_resource == "result" and method == "GET":
                        decision = self.authz_policy.authorize(
                            principal=principal,
                            action=Action.REQUEST_RESULT_READ,
                            resource=Resource.RESULT,
                            resource_owner_id=resource_owner_id,
                        )
                        if not decision.allowed:
                            return TransportResponse(
                                status_code=404,
                                headers={"Content-Type": "application/json"},
                                body={"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}},
                            )
                        return self.handle_get_result(req_id)

                    if sub_resource == "cancel" and method == "POST":
                        decision = self.authz_policy.authorize(
                            principal=principal,
                            action=Action.REQUEST_CANCEL,
                            resource=Resource.REQUEST,
                            resource_owner_id=resource_owner_id,
                        )
                        if not decision.allowed:
                            return TransportResponse(
                                status_code=404,
                                headers={"Content-Type": "application/json"},
                                body={"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}},
                            )
                        return self.handle_cancel(req_id)

                if len(parts) == 4 and parts[2] == "events" and parts[3] == "stream":
                    if method == "GET":
                        decision = self.authz_policy.authorize(
                            principal=principal,
                            action=Action.REQUEST_EVENTS_READ,
                            resource=Resource.EVENTS,
                            resource_owner_id=resource_owner_id,
                        )
                        if not decision.allowed:
                            return TransportResponse(
                                status_code=404,
                                headers={"Content-Type": "application/json"},
                                body={"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}},
                            )
                        after_seq_str = query_params.get("after_sequence")
                        after_seq = int(after_seq_str) if after_seq_str and after_seq_str.isdigit() else None
                        return self.handle_stream_events_sse(req_id, after_sequence=after_seq)

            raise TransportError(
                code=TransportErrorCode.INVALID_REQUEST,
                message=f"Endpoint '{method} {path}' not found.",
                status_code=404,
            )

        except TransportError as tex:
            return TransportResponse(
                status_code=tex.status_code,
                headers={"Content-Type": "application/json"},
                body=tex.to_dict(),
            )
        except ValueError as vex:
            tex = TransportError(code=TransportErrorCode.INVALID_REQUEST, message=str(vex), status_code=400)
            return TransportResponse(status_code=400, headers={"Content-Type": "application/json"}, body=tex.to_dict())
        except Exception as ex:
            tex = TransportError(code=TransportErrorCode.INTERNAL_TRANSPORT_ERROR, message=f"Internal transport error: {ex}", status_code=500)
            return TransportResponse(status_code=500, headers={"Content-Type": "application/json"}, body=tex.to_dict())

    def handle_submit(self, payload: Dict[str, Any], principal: Optional[Principal] = None) -> TransportResponse:
        """Handles POST /requests submission."""
        req_id = payload.get("request_id")
        objective = payload.get("objective")
        workspace = payload.get("workspace")
        project_id = payload.get("project_id")
        metadata = payload.get("metadata", {})
        options = payload.get("options", {})
        owner_id = payload.get("owner_principal_id") or (principal.principal_id if principal else None)

        if not objective or not workspace:
            raise TransportError(
                code=TransportErrorCode.INVALID_REQUEST,
                message="Fields 'objective' and 'workspace' are required.",
                status_code=400,
            )

        request = ServiceRequest.create(
            objective=objective,
            workspace=workspace,
            request_id=req_id,
            project_id=project_id,
            metadata=metadata,
            options=options,
            owner_principal_id=owner_id,
        )

        submitted_id = self._runtime.submit(request)
        return TransportResponse(
            status_code=202,
            headers={"Content-Type": "application/json"},
            body={"request_id": submitted_id, "status": "ACCEPTED"},
        )

    def handle_stream_events_sse(self, request_id: str, after_sequence: Optional[int] = None) -> TransportResponse:
        """Handles GET /requests/{request_id}/events/stream (SSE)."""
        status = self._runtime.get_status(request_id)
        if status is None:
            raise TransportError(
                code=TransportErrorCode.REQUEST_NOT_FOUND,
                message=f"Request '{request_id}' not found.",
                status_code=404,
            )

        stream_gen = EventStreamGenerator(self._runtime, request_id, after_sequence=after_sequence, poll_interval=0.1)
        frames = list(stream_gen.stream_sse_formatted())

        return TransportResponse(
            status_code=200,
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
            body="".join(frames),
        )

def create_fastapi_app(
    runtime: ADAServiceRuntime,
    auth_provider: Optional[AuthenticationProvider] = None,
    authz_policy: Optional[AuthorizationPolicy] = None,
):
    """
    Creates a FastAPI app instance routing endpoints and SSE stream to ADAServiceRuntime.
    Returns FastAPI app if fastapi is installed, otherwise None.
    """
    try:
        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse, StreamingResponse
    except ImportError:
        return None

    adapter = HTTPTransportAdapter(runtime, auth_provider=auth_provider, authz_policy=authz_policy)
    app = FastAPI(title="ADA Service API", version="0.1", description="External REST & SSE API transport for ADA Service Runtime")

    @app.post("/requests", status_code=202)
    async def submit_request(request: Request):
        raw_body = await request.body()
        headers = dict(request.headers)
        resp = adapter.route_request("POST", "/requests", body=raw_body, headers=headers)
        return JSONResponse(status_code=resp.status_code, content=resp.body)

    @app.get("/requests/{request_id}")
    async def get_status(request_id: str, request: Request):
        headers = dict(request.headers)
        resp = adapter.route_request("GET", f"/requests/{request_id}", headers=headers)
        return JSONResponse(status_code=resp.status_code, content=resp.body)

    @app.get("/requests/{request_id}/events")
    async def get_events(request_id: str, request: Request, after_sequence: Optional[int] = None):
        headers = dict(request.headers)
        params = {"after_sequence": str(after_sequence)} if after_sequence is not None else {}
        resp = adapter.route_request("GET", f"/requests/{request_id}/events", query_params=params, headers=headers)
        return JSONResponse(status_code=resp.status_code, content=resp.body)

    @app.get("/requests/{request_id}/events/stream")
    async def stream_events(request_id: str, request: Request, after_sequence: Optional[int] = None):
        headers = dict(request.headers)
        resp = adapter.route_request("GET", f"/requests/{request_id}/events/stream", query_params={"after_sequence": str(after_sequence)} if after_sequence else None, headers=headers)
        if resp.status_code != 200:
            return JSONResponse(status_code=resp.status_code, content=resp.body)
        return StreamingResponse(
            iter([resp.body]),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"}
        )

    @app.get("/requests/{request_id}/result")
    async def get_result(request_id: str, request: Request):
        headers = dict(request.headers)
        resp = adapter.route_request("GET", f"/requests/{request_id}/result", headers=headers)
        return JSONResponse(status_code=resp.status_code, content=resp.body)

    @app.post("/requests/{request_id}/cancel")
    async def cancel_request(request_id: str, request: Request):
        headers = dict(request.headers)
        resp = adapter.route_request("POST", f"/requests/{request_id}/cancel", headers=headers)
        return JSONResponse(status_code=resp.status_code, content=resp.body)

    return app
