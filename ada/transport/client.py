"""
ADA Transport Layer HTTP Client (Phase 12.5)
Pure Python HTTP client communicating with ADA Service Runtime over HTTP & SSE streaming.
Supports synthetic credential tokens for development and testing.
"""

import json
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from typing import Dict, Any, Optional, Generator
from ada.service.events import ServiceEvent, ServiceEventType

class HTTPTransportClient:
    """Client for consuming ADA HTTP Transport API and SSE event streams."""

    def __init__(self, base_url: str = "http://127.0.0.1:8000", credential: Optional[str] = "dev-token-a") -> None:
        self.base_url = base_url.rstrip("/")
        self.credential = credential

    def _send(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.credential:
            headers["Authorization"] = f"Bearer {self.credential}"

        data = json.dumps(payload).encode("utf-8") if payload is not None else None

        req = Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urlopen(req, timeout=10) as response:
                body = response.read().decode("utf-8")
                return json.loads(body) if body else {}
        except HTTPError as ex:
            body = ex.read().decode("utf-8")
            try:
                return json.loads(body)
            except Exception:
                return {"error": {"code": "HTTP_ERROR", "message": str(ex), "status_code": ex.code}}
        except URLError as ex:
            return {"error": {"code": "URL_ERROR", "message": str(ex), "status_code": 503}}

    def submit(self, objective: str, workspace: str, request_id: Optional[str] = None) -> Dict[str, Any]:
        payload = {"objective": objective, "workspace": workspace}
        if request_id:
            payload["request_id"] = request_id
        return self._send("POST", "/requests", payload)

    def get_status(self, request_id: str) -> Dict[str, Any]:
        return self._send("GET", f"/requests/{request_id}")

    def get_events(self, request_id: str, after_sequence: Optional[int] = None) -> Dict[str, Any]:
        path = f"/requests/{request_id}/events"
        if after_sequence is not None:
            path += f"?after_sequence={after_sequence}"
        return self._send("GET", path)

    def get_result(self, request_id: str) -> Dict[str, Any]:
        return self._send("GET", f"/requests/{request_id}/result")

    def cancel(self, request_id: str) -> Dict[str, Any]:
        return self._send("POST", f"/requests/{request_id}/cancel")

    def stream_events(self, request_id: str, after_sequence: Optional[int] = None) -> Generator[ServiceEvent, None, None]:
        """
        Polls or streams events for request_id starting after after_sequence.
        Yields ServiceEvent instances as they become available.
        """
        last_seq = after_sequence if after_sequence is not None else 0
        while True:
            res = self.get_events(request_id, after_sequence=last_seq)
            if "error" in res:
                return

            events_data = res.get("events", [])
            for e_dict in events_data:
                evt_type = ServiceEventType(e_dict["event_type"]) if e_dict["event_type"] in ServiceEventType._value2member_map_ else ServiceEventType.REQUEST_ACCEPTED
                evt = ServiceEvent.create(
                    request_id=e_dict["request_id"],
                    sequence=e_dict["sequence"],
                    event_type=evt_type,
                    project_id=e_dict.get("project_id"),
                    task_id=e_dict.get("task_id"),
                    payload=e_dict.get("payload"),
                )
                last_seq = evt.sequence
                yield evt
                if evt.event_type in (ServiceEventType.PROJECT_COMPLETED, ServiceEventType.REQUEST_FAILED, ServiceEventType.REQUEST_CANCELLED):
                    return

            status_res = self.get_status(request_id)
            status_val = status_res.get("status")
            if status_val in ("COMPLETED", "FAILED", "CANCELLED", "BLOCKED"):
                # Final check for events
                final_res = self.get_events(request_id, after_sequence=last_seq)
                for e_dict in final_res.get("events", []):
                    evt_type = ServiceEventType(e_dict["event_type"]) if e_dict["event_type"] in ServiceEventType._value2member_map_ else ServiceEventType.REQUEST_ACCEPTED
                    evt = ServiceEvent.create(
                        request_id=e_dict["request_id"],
                        sequence=e_dict["sequence"],
                        event_type=evt_type,
                        project_id=e_dict.get("project_id"),
                        task_id=e_dict.get("task_id"),
                        payload=e_dict.get("payload"),
                    )
                    last_seq = evt.sequence
                    yield evt
                return


class DirectTransportClient:
    """
    In-memory transport client communicating directly with ADAServiceRuntime
    via HTTPTransportAdapter, enforcing transport boundaries without requiring a network port.
    """

    def __init__(self, runtime: Optional[Any] = None, credential: Optional[str] = "dev-token-a") -> None:
        if runtime is None:
            from ada.service.runtime import ADAServiceRuntime
            runtime = ADAServiceRuntime()
        self.runtime = runtime
        self.credential = credential
        from ada.transport.http import HTTPTransportAdapter
        self.adapter = HTTPTransportAdapter(self.runtime)

    def _headers(self) -> Dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.credential:
            h["Authorization"] = f"Bearer {self.credential}"
        return h

    def submit(self, objective: str, workspace: str, request_id: Optional[str] = None) -> Dict[str, Any]:
        payload = {"objective": objective, "workspace": workspace}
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
        last_seq = after_sequence if after_sequence is not None else 0
        while True:
            res = self.get_events(request_id, after_sequence=last_seq)
            if "error" in res:
                return

            events_data = res.get("events", [])
            for e_dict in events_data:
                evt_type = ServiceEventType(e_dict["event_type"]) if e_dict["event_type"] in ServiceEventType._value2member_map_ else ServiceEventType.REQUEST_ACCEPTED
                evt = ServiceEvent.create(
                    request_id=e_dict["request_id"],
                    sequence=e_dict["sequence"],
                    event_type=evt_type,
                    project_id=e_dict.get("project_id"),
                    task_id=e_dict.get("task_id"),
                    payload=e_dict.get("payload"),
                )
                last_seq = evt.sequence
                yield evt
                if evt.event_type in (ServiceEventType.PROJECT_COMPLETED, ServiceEventType.REQUEST_FAILED, ServiceEventType.REQUEST_CANCELLED):
                    return

            status_res = self.get_status(request_id)
            status_val = status_res.get("status")
            if status_val in ("COMPLETED", "FAILED", "CANCELLED", "BLOCKED"):
                final_res = self.get_events(request_id, after_sequence=last_seq)
                for e_dict in final_res.get("events", []):
                    evt_type = ServiceEventType(e_dict["event_type"]) if e_dict["event_type"] in ServiceEventType._value2member_map_ else ServiceEventType.REQUEST_ACCEPTED
                    evt = ServiceEvent.create(
                        request_id=e_dict["request_id"],
                        sequence=e_dict["sequence"],
                        event_type=evt_type,
                        project_id=e_dict.get("project_id"),
                        task_id=e_dict.get("task_id"),
                        payload=e_dict.get("payload"),
                    )
                    last_seq = evt.sequence
                    yield evt
                return


def create_cli_client(
    server_url: Optional[str] = None,
    runtime: Optional[Any] = None,
    credential: Optional[str] = "dev-token-a",
):
    if server_url:
        return HTTPTransportClient(base_url=server_url, credential=credential)
    return DirectTransportClient(runtime=runtime, credential=credential)
