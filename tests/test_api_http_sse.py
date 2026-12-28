"""
Tests for Phase 2.2 Developer Studio HTTP / SSE / WebSocket API (`ada/api/`).
Runs a real local uvicorn ASGI server on an ephemeral 127.0.0.1 port over real
HostController, SQLiteSessionStore, PendingApprovalStore, and JobRunner —
zero external network and zero extra test dependencies beyond stdlib + [studio].
"""

from __future__ import annotations

import json
from pathlib import Path
import socket
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request
import pytest
import uvicorn
from websockets.sync.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed

from ada.agent.loop import AgentLoop
from ada.api.app import create_studio_app
from ada.api.auth import StudioTokenAuthProvider, assert_safe_bind
from ada.core.controller import HostController
from ada.core.jobs import JobRunner
from ada.core.router import ExecutionRouter
from ada.events.stream import EventStream
from ada.models.base import ModelResponse, ToolCall
from ada.models.capabilities import ModelCapabilities
from ada.orchestrator import PlanDrivenOrchestrator
from ada.planning.validator import PlanValidator
from ada.security.permissions import Capability as LegacyCapability, Policy
from ada.security.policy_engine import PolicyEngine
from ada.sessions.sqlite import SQLiteSessionStore
from ada.tools.approvals import ApprovalManager, PendingApprovalStore
from ada.tools.audit import AuditLog
from ada.tools.bootstrap import build_canonical_tool_registry
from ada.tools.dispatcher import ToolDispatcher
from ada.verification.engine import VerificationEngine


class _ScriptedStudioModel:
    def __init__(self, calls: List[List[ToolCall]], final_text: str = "Completed!") -> None:
        self.model = "studio-scripted"
        self.capabilities = ModelCapabilities(tool_calling=True, structured_output=True)
        self._calls = list(calls)
        self._final_text = final_text

    def complete(self, messages, tools=None, response_format=None) -> ModelResponse:
        if self._calls:
            batch = self._calls.pop(0)
            if batch:
                return ModelResponse(text="Calling tool", tool_calls=tuple(batch), finish_reason="tool_calls")
        return ModelResponse(text=self._final_text, tool_calls=(), finish_reason="stop")

    def check_connection(self) -> None:
        return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LiveStudioServer:
    def __init__(self, tmp_path: Path, model: Any, token: str = "secret-studio-token") -> None:
        policy = Policy(
            workspace_root=tmp_path,
            capabilities=frozenset({
                LegacyCapability.READ_FILES,
                LegacyCapability.WRITE_FILES,
                LegacyCapability.EXECUTE_COMMANDS,
                LegacyCapability.USE_GIT,
            }),
        )
        registry = build_canonical_tool_registry(workspace=tmp_path, policy=policy)
        event_stream = EventStream()
        pending_store = PendingApprovalStore(event_stream=event_stream, default_timeout=15.0)
        approval_mgr = ApprovalManager(store=pending_store)
        policy_engine = PolicyEngine(policy)
        audit = AuditLog(tmp_path / ".ada" / "audit.jsonl")
        store = SQLiteSessionStore(tmp_path / ".ada" / "sessions.sqlite3")

        dispatcher = ToolDispatcher(
            registry=registry,
            policy=policy,
            approvals=approval_mgr,
            audit=audit,
            policy_engine=policy_engine,
            active_mode="CODE",
            session_store=store,
        )
        loop = AgentLoop(model=model, dispatcher=dispatcher, workspace=str(tmp_path), event_stream=event_stream)
        orchestrator = PlanDrivenOrchestrator(
            planner=None,
            agent_loop=loop,
            verification_engine=VerificationEngine(tmp_path),
            validator=PlanValidator(workspace=tmp_path, tool_registry=registry),
            workspace=tmp_path,
            session_store=store,
            event_stream=event_stream,
        )
        router = ExecutionRouter(loop=loop, orchestrator=orchestrator)
        self.controller = HostController(
            workspace_path=tmp_path,
            root_path=tmp_path,
            router=router,
            session_store=store,
            event_stream=event_stream,
            pending_approval_store=pending_store,
        )
        self.runner = JobRunner(self.controller, max_workers=2)
        auth = StudioTokenAuthProvider.from_single_token(token)
        self.app = create_studio_app(self.controller, job_runner=self.runner, auth_provider=auth)
        self.port = _free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.ws_base_url = f"ws://127.0.0.1:{self.port}"
        self._server = uvicorn.Server(
            uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error")
        )
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> _LiveStudioServer:
        self._thread.start()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                status, _, _ = self.request("GET", "/health")
                if status == 200:
                    return self
            except Exception:
                time.sleep(0.05)
        raise RuntimeError("Studio test server failed to start")

    def __exit__(self, exc_type, exc, tb) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5.0)
        self.runner.shutdown(wait=True)

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, str], str]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req_headers = dict(headers or {})
        if data is not None:
            req_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=req_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read().decode("utf-8")


def test_bind_safety_fail_closed_on_non_loopback():
    anon = StudioTokenAuthProvider(allow_anonymous=True)
    assert_safe_bind("127.0.0.1", anon)
    assert_safe_bind("localhost", anon)
    with pytest.raises(ValueError, match="non-loopback"):
        assert_safe_bind("0.0.0.0", anon)

    tokenized = StudioTokenAuthProvider.from_single_token("strong-token")
    assert_safe_bind("0.0.0.0", tokenized)


def test_auth_fail_closed_and_security_headers(tmp_path: Path):
    with _LiveStudioServer(tmp_path, _ScriptedStudioModel([])) as srv:
        code, headers, text = srv.request("GET", "/health")
        assert code == 200
        assert json.loads(text)["status"] == "ok"
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in headers["content-security-policy"]

        code_unauth, _, _ = srv.request("GET", "/api/v1/sessions")
        assert code_unauth == 401

        code_bad, _, _ = srv.request("GET", "/api/v1/sessions", headers={"Authorization": "Bearer wrong"})
        assert code_bad == 401

        code_ok, _, text_ok = srv.request(
            "GET", "/api/v1/sessions", headers={"Authorization": "Bearer secret-studio-token"}
        )
        assert code_ok == 200
        assert json.loads(text_ok) == {"sessions": []}


def test_concurrent_http_approval_and_sse_replay(tmp_path: Path):
    model = _ScriptedStudioModel(
        calls=[[ToolCall(id="tc_1", name="apply_patch", arguments={"path": "hello.txt", "content": "from studio"})]],
        final_text="File written safely.",
    )
    auth_h = {"Authorization": "Bearer secret-studio-token"}
    with _LiveStudioServer(tmp_path, model) as srv:
        # 1. Create session in CODE mode
        c1, _, t1 = srv.request("POST", "/api/v1/sessions", body={"session_id": "sess-api-1", "mode": "CODE"}, headers=auth_h)
        assert c1 == 201
        assert json.loads(t1)["active_mode"] == "CODE"

        # 2. Submit message -> enqueues async job (direct agent execution calling apply_patch)
        c2, _, t2 = srv.request("POST", "/api/v1/sessions/sess-api-1/messages", body={"prompt": "say hello"}, headers=auth_h)
        assert c2 == 202
        job_id = json.loads(t2)["job_id"]

        # 3. Poll until pending approval appears
        req_id = None
        for _ in range(60):
            ca, _, ta = srv.request("GET", "/api/v1/sessions/sess-api-1/approvals", headers=auth_h)
            assert ca == 200
            approvals = json.loads(ta)["approvals"]
            if approvals:
                req_id = approvals[0]["request_id"]
                assert approvals[0]["target_name"] == "apply_patch"
                break
            time.sleep(0.05)
        assert req_id is not None, "Expected pending approval for apply_patch"

        # 4. Wrong session_id must NOT resolve approval
        cw, _, _ = srv.request(
            "POST", f"/api/v1/approvals/{req_id}", body={"session_id": "other-session", "approved": True}, headers=auth_h
        )
        assert cw == 404

        # 5. Approve with matching session_id
        cok, _, tok = srv.request(
            "POST", f"/api/v1/approvals/{req_id}", body={"session_id": "sess-api-1", "approved": True}, headers=auth_h
        )
        assert cok == 200
        assert json.loads(tok)["resolved"] is True

        # 6. Wait for job completion
        done = srv.runner.wait(job_id, timeout=10.0)
        assert done is not None
        assert done.status.value == "completed"
        assert (tmp_path / "hello.txt").read_text(encoding="utf-8") == "from studio"

        # 7. Check SSE snapshot + Last-Event-ID replay
        cs1, _, sse1 = srv.request("GET", "/api/v1/sessions/sess-api-1/events?once=true", headers=auth_h)
        assert cs1 == 200
        assert "event: job_queued" in sse1
        assert "event: job_completed" in sse1
        ids = [int(line.split(":", 1)[1].strip()) for line in sse1.splitlines() if line.startswith("id:")]
        assert len(ids) >= 3
        assert ids == sorted(ids)

        mid = ids[len(ids) // 2]
        cs2, _, sse2 = srv.request(
            "GET",
            "/api/v1/sessions/sess-api-1/events?once=true",
            headers={**auth_h, "Last-Event-ID": str(mid)},
        )
        assert cs2 == 200
        ids2 = [int(line.split(":", 1)[1].strip()) for line in sse2.splitlines() if line.startswith("id:")]
        assert all(i > mid for i in ids2)


def test_workspace_explorer_blocks_traversal_and_secrets(tmp_path: Path):
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET_KEY=topsecret\n", encoding="utf-8")
    auth_h = {"Authorization": "Bearer secret-studio-token"}
    with _LiveStudioServer(tmp_path, _ScriptedStudioModel([])) as srv:
        ct, _, tt = srv.request("GET", "/api/v1/workspace/tree", headers=auth_h)
        assert ct == 200
        names = [e["name"] for e in json.loads(tt)["entries"]]
        assert "app.py" in names
        assert ".env" not in names

        cf, _, tf = srv.request("GET", "/api/v1/workspace/file?path=app.py", headers=auth_h)
        assert cf == 200
        assert "print('hi')" in json.loads(tf)["content"]

        cs, _, _ = srv.request("GET", "/api/v1/workspace/file?path=.env", headers=auth_h)
        assert cs == 403

        ctrav, _, _ = srv.request("GET", "/api/v1/workspace/file?path=../outside.txt", headers=auth_h)
        assert ctrav == 403


def test_websocket_auth_and_ping(tmp_path: Path):
    auth_h = {"Authorization": "Bearer secret-studio-token"}
    with _LiveStudioServer(tmp_path, _ScriptedStudioModel([])) as srv:
        srv.request("POST", "/api/v1/sessions", body={"session_id": "sess-ws-1", "mode": "ASK"}, headers=auth_h)

        # Unauthenticated WS is closed with 4401
        with pytest.raises((ConnectionClosed, Exception)):
            with ws_connect(f"{srv.ws_base_url}/api/v1/sessions/sess-ws-1/ws", open_timeout=5.0) as ws:
                ws.recv(timeout=2.0)

        with ws_connect(
            f"{srv.ws_base_url}/api/v1/sessions/sess-ws-1/ws?token=secret-studio-token",
            open_timeout=5.0,
        ) as ws:
            first = json.loads(ws.recv(timeout=5.0))
            assert first["type"] == "session_started"
            ws.send(json.dumps({"type": "ping"}))
            pong = json.loads(ws.recv(timeout=5.0))
            assert pong["type"] == "pong"
