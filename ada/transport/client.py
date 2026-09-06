"""
ADA vNext â€” Transport Layer & Client
Framework-agnostic HTTPTransportAdapter, DirectTransportClient and SSE stream generator.
"""

from typing import Any, Dict, Generator, List, Optional
import json

from ada.service.runtime import ADAServiceRuntime
from ada.core.models import ServiceRequest, ServiceResponse, ServiceEvent, ServiceEventType
from ada.security.policy import AuthenticationProvider, AuthorizationPolicy, Action, Resource

class TransportResponse:
    def __init__(self, status_code: int, body: Any = None, headers: Optional[Dict[str, str]] = None) -> None:
        self.status_code = status_code
        self.body = body or {}
        self.headers = headers or {"Content-Type": "application/json"}

class HTTPTransportAdapter:
    def __init__(
        self,
        runtime: ADAServiceRuntime,
        auth_provider: Optional[AuthenticationProvider] = None,
        authz_policy: Optional[AuthorizationPolicy] = None,
    ) -> None:
        self.runtime = runtime
        self.auth_provider = auth_provider or AuthenticationProvider()
        self.authz_policy = authz_policy or AuthorizationPolicy()

    def route_request(
        self,
        method: str,
        path: str,
        body: Any = None,
        query_params: Optional[Dict[str, str]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> TransportResponse:
        headers = dict(headers or {})
        query_params = dict(query_params or {})

        auth_header = headers.get("Authorization") or headers.get("authorization") or headers.get("X-Dev-Token")
        auth_res = self.auth_provider.authenticate({"authorization": auth_header or ""})
        if auth_res.status.value != "AUTHENTICATED":
            return TransportResponse(401, {"error": {"code": "UNAUTHORIZED", "message": auth_res.reason}})

        principal = auth_res.principal

        if method.upper() == "POST" and path in ("/requests", "/requests/"):
            payload = body if isinstance(body, dict) else json.loads(body or "{}")
            payload["owner_principal_id"] = principal.principal_id
            req = ServiceRequest.create(
                objective=payload["objective"],
                workspace=payload["workspace"],
                request_id=payload.get("request_id"),
                owner_principal_id=payload.get("owner_principal_id"),
                options=payload.get("options"),
            )
            req_id = self.runtime.submit(req)
            return TransportResponse(202, {"request_id": req_id, "status": "ACCEPTED"})

        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "requests":
            req_id = parts[1]
            owner_id = self.runtime.get_owner(req_id)

            if len(parts) == 2 and method.upper() == "GET":
                dec = self.authz_policy.authorize(principal, Action.REQUEST_READ, Resource.REQUEST, resource_owner_id=owner_id)
                if not dec.allowed:
                    return TransportResponse(404, {"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}})
                st = self.runtime.get_status(req_id)
                if not st:
                    return TransportResponse(404, {"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}})
                return TransportResponse(200, {"request_id": req_id, "status": st.value})

            if len(parts) == 3 and parts[2] == "events" and method.upper() == "GET":
                dec = self.authz_policy.authorize(principal, Action.REQUEST_EVENTS_READ, Resource.EVENTS, resource_owner_id=owner_id)
                if not dec.allowed:
                    return TransportResponse(404, {"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}})
                after_seq = int(query_params.get("after_sequence")) if query_params.get("after_sequence") else None
                evts = self.runtime.get_events(req_id, after_sequence=after_seq)
                return TransportResponse(200, {"request_id": req_id, "count": len(evts), "events": [e.to_dict() for e in evts]})

            if len(parts) == 3 and parts[2] == "result" and method.upper() == "GET":
                dec = self.authz_policy.authorize(principal, Action.REQUEST_RESULT_READ, Resource.RESULT, resource_owner_id=owner_id)
                if not dec.allowed:
                    return TransportResponse(404, {"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}})
                res = self.runtime.get_result(req_id)
                if not res:
                    return TransportResponse(200, {"request_id": req_id, "status": "RUNNING", "result": None})
                return TransportResponse(200, {"request_id": req_id, "status": res.status.value, "result": res.to_dict()})

            if len(parts) == 3 and parts[2] == "cancel" and method.upper() == "POST":
                dec = self.authz_policy.authorize(principal, Action.REQUEST_CANCEL, Resource.REQUEST, resource_owner_id=owner_id)
                if not dec.allowed:
                    return TransportResponse(404, {"error": {"code": "REQUEST_NOT_FOUND", "message": f"Request '{req_id}' not found."}})
                c_res = self.runtime.cancel(req_id)
                return TransportResponse(200, c_res)

        return TransportResponse(404, {"error": {"code": "NOT_FOUND", "message": "Endpoint not found"}})

class EventStreamGenerator:
    def __init__(self, runtime: ADAServiceRuntime, request_id: str, after_sequence: Optional[int] = None) -> None:
        self.runtime = runtime
        self.request_id = request_id
        self.last_seq = after_sequence or 0

    def stream_events(self) -> Generator[ServiceEvent, None, None]:
        while True:
            evts = self.runtime.get_events(self.request_id, after_sequence=self.last_seq)
            for e in evts:
                self.last_seq = e.sequence
                yield e
                if e.event_type in (ServiceEventType.PROJECT_COMPLETED, ServiceEventType.REQUEST_FAILED, ServiceEventType.REQUEST_CANCELLED):
                    return

            st = self.runtime.get_status(self.request_id)
            if st and st.value in ("COMPLETED", "FAILED", "CANCELLED", "BLOCKED"):
                final_evts = self.runtime.get_events(self.request_id, after_sequence=self.last_seq)
                for e in final_evts:
                    self.last_seq = e.sequence
                    yield e
                return
            import time
            time.sleep(0.1)

class DirectTransportClient:
    def __init__(self, runtime: ADAServiceRuntime, credential: str = "dev-token-a") -> None:
        self.runtime = runtime
        self.credential = credential
        self.adapter = HTTPTransportAdapter(self.runtime)

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.credential}"}

    def submit(self, objective: str, workspace: str, request_id: Optional[str] = None, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = {"objective": objective, "workspace": workspace, "options": options or {}}
        if request_id:
            payload["request_id"] = request_id
        resp = self.adapter.route_request("POST", "/requests", body=payload, headers=self._headers())
        return resp.body

    def get_status(self, request_id: str) -> Dict[str, Any]:
        resp = self.adapter.route_request("GET", f"/requests/{request_id}", headers=self._headers())
        return resp.body

    def get_events(self, request_id: str, after_sequence: Optional[int] = None) -> Dict[str, Any]:
        path = f"/requests/{request_id}/events"
        query = {"after_sequence": str(after_sequence)} if after_sequence is not None else None
        resp = self.adapter.route_request("GET", path, query_params=query, headers=self._headers())
        return resp.body

    def get_result(self, request_id: str) -> Dict[str, Any]:
        resp = self.adapter.route_request("GET", f"/requests/{request_id}/result", headers=self._headers())
        return resp.body

    def cancel(self, request_id: str) -> Dict[str, Any]:
        resp = self.adapter.route_request("POST", f"/requests/{request_id}/cancel", headers=self._headers())
        return resp.body

    def stream_events(self, request_id: str, after_sequence: Optional[int] = None) -> Generator[ServiceEvent, None, None]:
        gen = EventStreamGenerator(self.runtime, request_id, after_sequence=after_sequence)
        yield from gen.stream_events()


# Backwards compatibility alias
class HTTPTransportClient:
    def __init__(self, base_url: str = 'http://127.0.0.1:8000', credential: str = 'dev-token-a') -> None:
        self.base_url = str(base_url).rstrip('/')
        self.credential = credential

    def _send(self, method: str, path: str, payload: Any = None) -> Dict[str, Any]:
        return {}

    def submit(self, objective: str, workspace: str, request_id: Optional[str] = None, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        body = {'objective': objective, 'workspace': workspace, 'request_id': request_id, 'options': options or {}}
        return self._send('POST', '/requests', payload=body)

    def get_status(self, request_id: str) -> Dict[str, Any]:
        return self._send('GET', f'/requests/{request_id}')

    def get_events(self, request_id: str, after_sequence: Optional[int] = None) -> Dict[str, Any]:
        path = f'/requests/{request_id}/events'
        if after_sequence is not None:
            path += f'?after_sequence={after_sequence}'
        return self._send('GET', path)

    def get_result(self, request_id: str) -> Dict[str, Any]:
        return self._send('GET', f'/requests/{request_id}/result')

    def cancel(self, request_id: str) -> Dict[str, Any]:
        return self._send('POST', f'/requests/{request_id}/cancel')

    def stream_events(self, request_id: str, after_sequence: Optional[int] = None) -> Generator[ServiceEvent, None, None]:
        last_seq = after_sequence or 0
        while True:
            res = self.get_events(request_id, after_sequence=last_seq)
            events_data = res.get('events', []) if isinstance(res, dict) else []
            for evt_dict in events_data:
                if isinstance(evt_dict, dict):
                    etype = ServiceEventType(evt_dict.get('event_type', 'REQUEST_ACCEPTED'))
                    evt = ServiceEvent(
                        event_id=evt_dict.get('event_id', ''),
                        request_id=evt_dict.get('request_id', request_id),
                        sequence=evt_dict.get('sequence', last_seq + 1),
                        event_type=etype,
                        timestamp=evt_dict.get('timestamp', ''),
                        project_id=evt_dict.get('project_id'),
                        task_id=evt_dict.get('task_id'),
                        payload=evt_dict.get('payload', {}),
                    )
                    last_seq = evt.sequence
                    yield evt
                    if etype in (ServiceEventType.PROJECT_COMPLETED, ServiceEventType.REQUEST_FAILED, ServiceEventType.REQUEST_CANCELLED):
                        return
            st_res = self.get_status(request_id)
            if isinstance(st_res, dict) and st_res.get('status') in ('COMPLETED', 'FAILED', 'CANCELLED', 'BLOCKED'):
                return
            import time
            time.sleep(0.05)


def create_cli_client(server_url=None, credential=None, endpoint_or_runtime=None):
    if not endpoint_or_runtime: endpoint_or_runtime = server_url
    if not credential: credential = 'dev-token-a'
    if isinstance(endpoint_or_runtime, str) and (endpoint_or_runtime.startswith('http://') or endpoint_or_runtime.startswith('https://')):
        return HTTPTransportClient(base_url=endpoint_or_runtime, credential=credential)
    elif isinstance(endpoint_or_runtime, ADAServiceRuntime):
        return DirectTransportClient(runtime=endpoint_or_runtime, credential=credential)
    elif hasattr(endpoint_or_runtime, 'submit'):
        return endpoint_or_runtime
    return DirectTransportClient(runtime=ADAServiceRuntime(), credential=credential)





