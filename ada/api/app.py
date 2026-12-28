"""
FastAPI application factory for ADA Developer Studio (Phase 2.2).
Exposes HostController + JobRunner over HTTP, SSE, and WebSocket with
strict authentication, workspace confinement, secret blocking, and CSP headers.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from ada.api.auth import StudioTokenAuthProvider
from ada.api.schemas import (
    CreateSessionRequest,
    ResolveApprovalRequest,
    SubmitMessageRequest,
    UpdateModeRequest,
)
from ada.api.stream import format_sse_frame, iter_session_events
from ada.core.controller import HostController
from ada.core.jobs import JobRunner
from ada.security.auth import AuthenticationProvider, AuthenticationStatus, Principal
from ada.security.policy import PathPolicy, PathTraversalError, WorkspaceViolationError

SENSITIVE_FILENAMES = frozenset({
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
    "secrets.json",
})
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".secret")
IGNORED_TREE_DIRS = frozenset({".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache", ".mypy_cache"})


def _is_sensitive_file(path: Path) -> bool:
    name = path.name.lower()
    if name in SENSITIVE_FILENAMES or name.startswith(".env."):
        return True
    if any(name.endswith(suf) for suf in SENSITIVE_SUFFIXES):
        return True
    parts = {p.lower() for p in path.parts}
    if ".git" in parts:
        return True
    return False


def _serialize_plan(plan: Any) -> Optional[Dict[str, Any]]:
    if plan is None:
        return None
    if hasattr(plan, "to_dict"):
        return plan.to_dict()
    return None


def _serialize_pending_approval(req: Any) -> Dict[str, Any]:
    return {
        "request_id": getattr(req, "request_id", ""),
        "session_id": getattr(req, "session_id", ""),
        "target_type": getattr(getattr(req, "target_type", None), "value", str(getattr(req, "target_type", "ACTION"))),
        "target_name": getattr(req, "target_name", ""),
        "details": dict(getattr(req, "details", {}) or {}),
        "status": getattr(getattr(req, "status", None), "value", str(getattr(req, "status", "PENDING"))),
    }


def create_studio_app(
    controller: HostController,
    *,
    job_runner: Optional[JobRunner] = None,
    auth_provider: Optional[AuthenticationProvider] = None,
    allowed_origins: Optional[List[str]] = None,
    static_dir: Optional[Path] = None,
) -> FastAPI:
    """
    Builds the FastAPI Developer Studio application bound to an existing HostController.
    """
    runner = job_runner or JobRunner(controller)
    auth = auth_provider or StudioTokenAuthProvider(allow_anonymous=True)
    path_policy = PathPolicy(controller.workspace)

    app = FastAPI(
        title="ADA Developer Studio API",
        version="0.4.2",
        docs_url=None,
        redoc_url=None,
    )
    app.state.controller = controller
    app.state.job_runner = runner
    app.state.auth_provider = auth

    origins = allowed_origins or [
        "http://127.0.0.1:8765",
        "http://localhost:8765",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
    )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "connect-src 'self' ws: wss:; "
            "frame-ancestors 'none'"
        )
        return response

    def _authenticate_credentials(authorization: Optional[str], token_query: Optional[str]) -> Principal:
        creds: Dict[str, Any] = {}
        if authorization:
            creds["authorization"] = authorization
        elif token_query:
            creds["token"] = token_query
        res = auth.authenticate(creds)
        if res.status != AuthenticationStatus.AUTHENTICATED or res.principal is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=res.reason or "Unauthorized",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return res.principal

    def require_principal(
        authorization: Optional[str] = Header(default=None),
        token: Optional[str] = Query(default=None),
    ) -> Principal:
        return _authenticate_credentials(authorization, token)

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "version": "0.4.2",
            "workspace": controller.workspace.name,
            "active_sessions": len(controller._active_sessions),
        }

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------

    @app.post("/api/v1/sessions", status_code=status.HTTP_201_CREATED)
    def create_session(
        body: CreateSessionRequest,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        try:
            state = controller.start_session(session_id=body.session_id, mode=body.mode)
        except ValueError as err:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err)) from err
        return {
            "session_id": state.session_id,
            "active_mode": state.active_mode,
            "workspace_path": str(controller.workspace),
            "active_plan": _serialize_plan(state.active_plan),
        }

    @app.get("/api/v1/sessions")
    def list_sessions(_principal: Principal = Depends(require_principal)) -> Dict[str, Any]:
        sessions = controller.session_store.list_sessions()
        return {"sessions": sessions}

    @app.get("/api/v1/sessions/{session_id}")
    def get_session(
        session_id: str,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        session = controller.session_store.load(session_id)
        if session is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session not found: {session_id}")
        state = session.state
        active_plan_dict = _serialize_plan(getattr(state, "active_plan", None))
        plan_meta = (active_plan_dict or {}).get("metadata") or {}
        return {
            "session_id": session.session_id,
            "active_mode": getattr(state, "active_mode", "CODE") if state else "CODE",
            "workspace_path": str(controller.workspace),
            "messages": list(session.messages or []),
            "active_plan": active_plan_dict,
            "goal_domain": plan_meta.get("goal_domain"),
            "goal_evaluation": plan_meta.get("goal_evaluation"),
            "verification_summary": plan_meta.get("verification_summary", []),
            "metadata": dict(getattr(state, "metadata", {}) or {}),
        }

    @app.patch("/api/v1/sessions/{session_id}/mode")
    def update_session_mode(
        session_id: str,
        body: UpdateModeRequest,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        try:
            state = controller.set_session_mode(session_id, body.mode)
        except ValueError as err:
            msg = str(err)
            code = status.HTTP_404_NOT_FOUND if "not found" in msg.lower() else status.HTTP_400_BAD_REQUEST
            raise HTTPException(status_code=code, detail=msg) from err
        return {"session_id": session_id, "active_mode": state.active_mode}

    # ------------------------------------------------------------------
    # Messages & Jobs
    # ------------------------------------------------------------------

    @app.post("/api/v1/sessions/{session_id}/messages", status_code=status.HTTP_202_ACCEPTED)
    def submit_message(
        session_id: str,
        body: SubmitMessageRequest,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        try:
            record = runner.submit(session_id=session_id, prompt=body.prompt, metadata=body.metadata)
        except ValueError as err:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(err)) from err
        return record.to_dict()

    @app.get("/api/v1/jobs")
    def list_jobs(
        session_id: Optional[str] = Query(default=None),
        job_status: Optional[str] = Query(default=None, alias="status"),
        limit: int = Query(default=50, ge=1, le=500),
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        jobs = [j.to_dict() for j in runner.list_jobs(session_id=session_id, status=job_status, limit=limit)]
        return {"jobs": jobs}

    @app.get("/api/v1/jobs/{job_id}")
    def get_job(
        job_id: str,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        rec = runner.get_job(job_id)
        if rec is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job not found: {job_id}")
        return rec.to_dict()

    @app.post("/api/v1/jobs/{job_id}/cancel")
    def cancel_job(
        job_id: str,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        rec = runner.get_job(job_id)
        if rec is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job not found: {job_id}")
        cancelled = runner.cancel(job_id)
        updated = runner.get_job(job_id)
        return {
            "job_id": job_id,
            "cancelled": cancelled,
            "status": updated.status.value if updated else rec.status.value,
        }

    # ------------------------------------------------------------------
    # Events (SSE + WebSocket)
    # ------------------------------------------------------------------

    @app.get("/api/v1/sessions/{session_id}/events")
    async def session_events_sse(
        session_id: str,
        after_sequence: int = Query(default=0, ge=0),
        once: bool = Query(default=False),
        last_event_id: Optional[str] = Header(default=None, alias="Last-Event-ID"),
        _principal: Principal = Depends(require_principal),
    ) -> StreamingResponse:
        if session_id not in controller._active_sessions and controller.session_store.load(session_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session not found: {session_id}")

        start_seq = after_sequence
        if last_event_id and last_event_id.isdigit():
            start_seq = max(start_seq, int(last_event_id))

        async def _generator() -> Any:
            async for item in iter_session_events(runner, session_id=session_id, after_sequence=start_seq, once=once):
                if item.get("heartbeat"):
                    yield ": heartbeat\n\n"
                else:
                    yield format_sse_frame(item)

        return StreamingResponse(
            _generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.websocket("/api/v1/sessions/{session_id}/ws")
    async def session_websocket(
        websocket: WebSocket,
        session_id: str,
        after_sequence: int = Query(default=0, ge=0),
        token: Optional[str] = Query(default=None),
    ) -> None:
        auth_header = websocket.headers.get("authorization")
        try:
            _authenticate_credentials(auth_header, token)
        except HTTPException:
            await websocket.close(code=4401)
            return

        if session_id not in controller._active_sessions and controller.session_store.load(session_id) is None:
            await websocket.close(code=4404)
            return

        await websocket.accept()

        async def _pump_outbound() -> None:
            async for item in iter_session_events(runner, session_id=session_id, after_sequence=after_sequence):
                if item.get("heartbeat"):
                    await websocket.send_json({"type": "heartbeat", "sequence": item["sequence"]})
                else:
                    await websocket.send_json(item)

        outbound_task = asyncio.create_task(_pump_outbound())
        try:
            while True:
                raw_msg = await websocket.receive_text()
                try:
                    cmd = json.loads(raw_msg)
                except Exception:
                    await websocket.send_json({"type": "error", "error": "Invalid JSON message"})
                    continue
                msg_type = str(cmd.get("type", "")).lower()
                if msg_type == "message" and cmd.get("prompt"):
                    rec = runner.submit(session_id=session_id, prompt=str(cmd["prompt"]))
                    await websocket.send_json({"type": "job_accepted", "job": rec.to_dict()})
                elif msg_type == "cancel" and cmd.get("job_id"):
                    ok = runner.cancel(str(cmd["job_id"]))
                    await websocket.send_json({"type": "cancel_ack", "job_id": str(cmd["job_id"]), "cancelled": ok})
                elif msg_type == "approval" and cmd.get("request_id"):
                    ok = controller.resolve_approval(
                        request_id=str(cmd["request_id"]),
                        approved=bool(cmd.get("approved", False)),
                        session_id=session_id,
                    )
                    await websocket.send_json({"type": "approval_ack", "request_id": str(cmd["request_id"]), "resolved": ok})
                elif msg_type == "ping":
                    await websocket.send_json({"type": "pong"})
        except WebSocketDisconnect:
            pass
        finally:
            outbound_task.cancel()
            try:
                await outbound_task
            except asyncio.CancelledError:
                pass

    # ------------------------------------------------------------------
    # Approvals
    # ------------------------------------------------------------------

    @app.get("/api/v1/sessions/{session_id}/approvals")
    def list_approvals(
        session_id: str,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        store = controller.pending_approval_store
        if store is None:
            return {"approvals": []}
        pending = store.get_pending_requests(session_id)
        return {"approvals": [_serialize_pending_approval(r) for r in pending]}

    @app.post("/api/v1/approvals/{request_id}")
    def resolve_approval(
        request_id: str,
        body: ResolveApprovalRequest,
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        resolved = controller.resolve_approval(
            request_id=request_id,
            approved=body.approved,
            session_id=body.session_id,
        )
        if not resolved:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Pending approval '{request_id}' not found for session '{body.session_id}'",
            )
        return {
            "request_id": request_id,
            "session_id": body.session_id,
            "approved": body.approved,
            "resolved": True,
        }

    # ------------------------------------------------------------------
    # Workspace Explorer (Read-Only, PathPolicy + Secret-Blocked)
    # ------------------------------------------------------------------

    @app.get("/api/v1/workspace/tree")
    def workspace_tree(
        path: str = Query(default="."),
        max_depth: int = Query(default=3, ge=1, le=8),
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        try:
            target = path_policy.validate_path(path or ".")
        except (PathTraversalError, WorkspaceViolationError) as err:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(err)) from err

        if not target.exists() or not target.is_dir():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Directory not found")

        def _walk(curr: Path, depth: int) -> List[Dict[str, Any]]:
            entries: List[Dict[str, Any]] = []
            try:
                children = sorted(curr.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                return entries
            for child in children:
                if child.name in IGNORED_TREE_DIRS or _is_sensitive_file(child):
                    continue
                if child.is_symlink():
                    try:
                        path_policy.validate_path(child.resolve())
                    except Exception:
                        continue
                rel = child.relative_to(controller.workspace).as_posix()
                if child.is_dir():
                    node: Dict[str, Any] = {"name": child.name, "path": rel, "type": "dir"}
                    if depth < max_depth:
                        node["children"] = _walk(child, depth + 1)
                    entries.append(node)
                else:
                    try:
                        size = child.stat().st_size
                    except OSError:
                        size = 0
                    entries.append({"name": child.name, "path": rel, "type": "file", "size": size})
            return entries

        return {
            "workspace": controller.workspace.name,
            "root": target.relative_to(controller.workspace).as_posix() if target != controller.workspace else ".",
            "entries": _walk(target, 1),
        }

    @app.get("/api/v1/workspace/file")
    def workspace_file(
        path: str = Query(..., min_length=1),
        max_bytes: int = Query(default=200_000, ge=1024, le=1_000_000),
        _principal: Principal = Depends(require_principal),
    ) -> Dict[str, Any]:
        try:
            target = path_policy.validate_path(path)
        except (PathTraversalError, WorkspaceViolationError) as err:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(err)) from err

        if _is_sensitive_file(target):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access to sensitive file is blocked")

        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

        raw = target.read_bytes()
        truncated = len(raw) > max_bytes
        content = raw[:max_bytes].decode("utf-8", errors="replace")
        return {
            "path": target.relative_to(controller.workspace).as_posix(),
            "size": len(raw),
            "truncated": truncated,
            "content": content,
        }

    @app.get("/api/v1/workspace/git")
    def workspace_git(_principal: Principal = Depends(require_principal)) -> Dict[str, Any]:
        ws = controller.workspace
        if not (ws / ".git").exists():
            return {"is_git_repo": False, "status": "", "diff": ""}

        def _git(args: List[str]) -> str:
            try:
                proc = subprocess.run(
                    ["git", *args],
                    cwd=str(ws),
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                return proc.stdout
            except Exception:
                return ""

        return {
            "is_git_repo": True,
            "branch": _git(["rev-parse", "--abbrev-ref", "HEAD"]).strip(),
            "status": _git(["status", "--short"]),
            "diff": _git(["diff"])[:100_000],
        }

    # ------------------------------------------------------------------
    # Data & Knowledge AI Routes (Phase 4.3)
    # ------------------------------------------------------------------
    from ada.api.routes_knowledge import build_knowledge_router
    from ada.knowledge.analytics import AnalyticsEngine
    from ada.knowledge.service import KnowledgeService

    knowledge_service = KnowledgeService(controller.workspace, use_ollama_if_available=False)
    analytics_engine = AnalyticsEngine(controller.workspace, knowledge_service.store)
    app.state.knowledge_service = knowledge_service
    app.state.analytics_engine = analytics_engine
    app.include_router(build_knowledge_router(knowledge_service, analytics_engine, require_principal))

    # ------------------------------------------------------------------
    # Optional Static Web Studio UI Mount (Phase 2.4)
    # ------------------------------------------------------------------

    resolved_static = static_dir
    if resolved_static is None:
        candidate = Path(__file__).resolve().parents[2] / "web-studio"
        if candidate.is_dir() and (candidate / "index.html").is_file():
            resolved_static = candidate

    if resolved_static is not None and resolved_static.is_dir():
        assets_dir = resolved_static / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="studio-assets")

        @app.get("/", response_class=HTMLResponse)
        def serve_studio_index() -> Any:
            index_file = resolved_static / "index.html"
            if index_file.is_file():
                return FileResponse(str(index_file), media_type="text/html; charset=utf-8")
            return HTMLResponse("<h1>ADA Developer Studio</h1>")

    return app
