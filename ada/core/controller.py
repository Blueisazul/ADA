"""
ADA 0.4 Core HostController Boundary & Facade.
Provides a stable, decoupled entry point for any Host (CLI, VS Code, Test Harnesses).
Isolates UI hosts from AgentLoop, PlanDrivenOrchestrator, Planner, Runtime, and SQL persistence details.
"""

from dataclasses import dataclass, field
from pathlib import Path

from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid

from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.application import build_orchestrated_application
from ada.core.router import ExecutionRouter
from ada.domain.session import SessionState
from ada.orchestrator import PlanDrivenOrchestrator
from ada.runtime.action import AgentAction
from ada.sessions.models import Session
from ada.sessions.sqlite import SQLiteSessionStore


@dataclass(frozen=True)
class HostResult:
    """Stable, decoupled DTO returned by HostController to Hosts."""
    session_id: str
    success: bool
    status: str          # "completed" | "cancelled" | "error" | "verification_failed"
    output: str
    summary: str
    mode_used: str       # "direct_agent" | "planned_orchestration"
    iterations: int = 0
    errors: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


class HostController:
    """
    Core Host Boundary Facade.
    Composes SessionStore, ExecutionRouter, AgentLoop, Orchestrator, and LocalRuntime
    without exposing internal Core abstractions to the Host.
    """

    def __init__(
        self,
        workspace_path: Optional[Path] = None,
        approval_callback: Optional[Callable[[str], bool]] = None,
        root_path: Optional[Path] = None,
        router: Optional[ExecutionRouter] = None,
        session_store: Optional[SQLiteSessionStore] = None,
    ) -> None:
        self.root_path = (root_path or Path.cwd()).resolve()
        self.workspace_path = (workspace_path or self.root_path).resolve()

        if router is not None:
            self.router = router
            self.orchestrator = router.orchestrator
            self.loop = router.loop
            self.workspace = self.workspace_path
        else:
            orchestrator, loop, ws = build_orchestrated_application(
                root=self.root_path,
                approval_callback=approval_callback,
                workspace_override=self.workspace_path,
            )
            self.orchestrator = orchestrator
            self.loop = loop
            self.workspace = ws
            self.router = ExecutionRouter(self.loop, self.orchestrator)

        self.session_store = session_store or SQLiteSessionStore(self.workspace / ".ada/sessions.sqlite3")
        self._active_sessions: Dict[str, Tuple[Session, AgentState]] = {}

    def start_session(
        self,
        session_id: Optional[str] = None,
        mode: str = "CODE",
    ) -> SessionState:
        """
        Starts or resumes a session. Loads existing history from SessionStore if session_id is provided.
        Returns the canonical SessionState.
        """
        existing_session = None
        if session_id:
            existing_session = self.session_store.load(session_id)

        if existing_session is not None:
            session = existing_session
        else:
            sid = session_id or uuid.uuid4().hex
            session = Session(session_id=sid, messages=[], workspace_path=str(self.workspace))

        state = AgentState()
        state.messages = list(session.messages)

        # Update active mode on canonical SessionState
        session.state.active_mode = mode
        self._active_sessions[session.session_id] = (session, state)

        # Persist session initial state
        self.session_store.save(session)
        return session.state

    def send_message(
        self,
        session_id: str,
        prompt: str,
        on_event: Optional[Callable[[Any], None]] = None,
    ) -> HostResult:
        """
        Executes a user message by delegating routing to ExecutionRouter.
        Updates conversation state and persists the session.
        """
        if session_id not in self._active_sessions:
            # Attempt lazy load
            loaded = self.session_store.load(session_id)
            if loaded is None:
                raise ValueError(f"Session not found: {session_id}")
            state = AgentState()
            state.messages = list(loaded.messages)
            self._active_sessions[session_id] = (loaded, state)

        session, state = self._active_sessions[session_id]

        mode_used, output_text, success, status = self.router.route_and_execute(
            prompt, state=state, on_event=on_event
        )

        # Sync session messages with state
        session.messages = list(state.messages)
        self.session_store.save(session)

        summary_text = output_text[:200] if output_text else ""

        return HostResult(
            session_id=session_id,
            success=success,
            status=status,
            output=output_text,
            summary=summary_text,
            mode_used=mode_used,
            iterations=state.iterations,
            errors=state.consecutive_errors,
            metadata={"cancelled": state.cancelled},
        )

    def cancel_execution(self, session_id: str) -> bool:
        """
        Cooperative cancellation request. Sets state.cancelled = True on active session.
        Returns True if cancellation signal was set, False if session not found.
        """
        if session_id in self._active_sessions:
            _, state = self._active_sessions[session_id]
            state.cancelled = True
            return True
        return False

    def close_session(self, session_id: str) -> None:
        """Flushes session state to SessionStore and closes active handle."""
        if session_id in self._active_sessions:
            session, _ = self._active_sessions.pop(session_id)
            self.session_store.save(session)

    def get_session(self, session_id: str) -> Optional[SessionState]:
        """Returns canonical SessionState for a session_id, or None if not found."""
        if session_id in self._active_sessions:
            return self._active_sessions[session_id][0].state
        loaded = self.session_store.load(session_id)
        return loaded.state if loaded else None

    def list_sessions(self) -> List[str]:
        """Lists all session ids stored in SessionStore."""
        return self.session_store.list_ids()

    def check_connection(self) -> Dict[str, Any]:
        """Verifies the model provider connection."""
        try:
            self.loop.model.check_connection()
            model_name = getattr(self.loop.model, "model", "configured model")
            return {"status": "ok", "model": model_name}
        except Exception as error:
            return {"status": "error", "error": str(error)}

    def fetch_web(self, url: str) -> str:
        """Convenience method for web fetch tool."""
        res = self.loop.runtime.execute_action(
            AgentAction.create("fetch_web", {"url": url, "purpose": "CLI connectivity check"})
        )
        if res.success:
            return res.output
        raise RuntimeError(res.error or "Web fetch failed")

    def search_web(self, query: str) -> str:
        """Convenience method for web search tool."""
        res = self.loop.runtime.execute_action(
            AgentAction.create("search_web", {"query": query})
        )
        if res.success:
            return res.output
        raise RuntimeError(res.error or "Web search failed")
