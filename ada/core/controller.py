"""
ADA 0.4 Core HostController Boundary & Facade.
Provides a stable, decoupled entry point for any Host (CLI, VS Code, Test Harnesses).
Isolates UI hosts from AgentLoop, PlanDrivenOrchestrator, Planner, Runtime, and SQL persistence details.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid

from ada.agent.events import AgentEvent
from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.application import build_orchestrated_application, _DEFAULT_CHECKPOINT
from ada.core.router import ExecutionRouter
from ada.domain.session import SessionState
from ada.events.models import Event
from ada.events.stream import EventStream, SubscriptionHandle
from ada.events.types import EventType
from ada.orchestrator import PlanDrivenOrchestrator
from ada.runtime.action import AgentAction
from ada.security.modes import ModeRegistry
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
    Composes SessionStore, ExecutionRouter, AgentLoop, Orchestrator, LocalRuntime, and EventStream
    without exposing internal Core abstractions to the Host.
    """

    def __init__(
        self,
        workspace_path: Optional[Path] = None,
        approval_callback: Optional[Callable[..., bool]] = None,
        root_path: Optional[Path] = None,
        router: Optional[ExecutionRouter] = None,
        session_store: Optional[SQLiteSessionStore] = None,
        event_stream: Optional[EventStream] = None,
        pending_approval_store: Optional[Any] = None,
        approval_timeout: float = 120.0,
        checkpoint_manager: Optional[Any] = _DEFAULT_CHECKPOINT,
    ) -> None:
        self.root_path = (root_path or Path.cwd()).resolve()
        self.workspace_path = (workspace_path or self.root_path).resolve()
        self.event_stream = event_stream or EventStream()
        self.pending_approval_store = pending_approval_store

        if self.pending_approval_store is None and approval_callback is None:
            from ada.tools.approvals import PendingApprovalStore
            self.pending_approval_store = PendingApprovalStore(
                event_stream=self.event_stream,
                default_timeout=approval_timeout,
            )

        if self.pending_approval_store and getattr(self.pending_approval_store, "event_stream", None) is None:
            self.pending_approval_store.event_stream = self.event_stream

        eff_approval_callback = approval_callback
        if eff_approval_callback is None and self.pending_approval_store is not None:
            eff_approval_callback = self.pending_approval_store.request_approval

        if router is not None:
            self.router = router
            self.orchestrator = router.orchestrator
            self.loop = router.loop
            self.workspace = self.workspace_path
            self.loop.event_stream = self.event_stream
            if hasattr(self.orchestrator, "event_stream"):
                self.orchestrator.event_stream = self.event_stream
            if checkpoint_manager is not _DEFAULT_CHECKPOINT:
                self.checkpoint_manager = checkpoint_manager
            else:
                self.checkpoint_manager = (
                    getattr(self.orchestrator, "checkpoint_manager", None)
                    or getattr(self.loop.dispatcher, "checkpoint_manager", None)
                )
        else:
            orchestrator, loop, ws = build_orchestrated_application(
                root=self.root_path,
                approval_callback=eff_approval_callback,
                workspace_override=self.workspace_path,
                pending_approval_store=self.pending_approval_store,
                checkpoint_manager=checkpoint_manager,
                event_stream=self.event_stream,
            )
            self.orchestrator = orchestrator
            self.loop = loop
            self.workspace = ws
            self.loop.event_stream = self.event_stream
            if hasattr(self.orchestrator, "event_stream"):
                self.orchestrator.event_stream = self.event_stream
            self.router = ExecutionRouter(self.loop, self.orchestrator)
            self.checkpoint_manager = getattr(self.orchestrator, "checkpoint_manager", None)

        self.session_store = session_store or SQLiteSessionStore(self.workspace / ".ada/sessions.sqlite3")
        self._active_sessions: Dict[str, Tuple[Session, AgentState]] = {}


    def subscribe(
        self,
        callback: Callable[[Event], None],
        session_id: Optional[str] = None,
    ) -> SubscriptionHandle:
        """Subscribes a callback to EventStream for session_id or globally."""
        return self.event_stream.subscribe(callback, session_id=session_id)

    def unsubscribe(self, handle: SubscriptionHandle) -> None:
        """Unsubscribes a handle from EventStream."""
        self.event_stream.unsubscribe(handle)

    def start_session(
        self,
        session_id: Optional[str] = None,
        mode: str = "CODE",
    ) -> SessionState:
        """
        Starts or resumes a session. Loads existing history from SessionStore if session_id is provided.
        Returns the canonical SessionState.
        """
        clean_mode = (mode or "CODE").strip().upper()
        if not ModeRegistry.has(clean_mode):
            raise ValueError(f"Invalid mode '{mode}'. Mode must be registered in ModeRegistry.")

        existing_session = None
        if session_id:
            existing_session = self.session_store.load(session_id)

        if existing_session is not None:
            session = existing_session
        else:
            sid = session_id or uuid.uuid4().hex
            session = Session(session_id=sid, messages=[], workspace_path=str(self.workspace))

        state = AgentState()
        state.session_id = session.session_id
        state.messages = list(session.messages)

        # Update active mode on canonical SessionState & sync dispatcher
        session.state.active_mode = clean_mode
        self._active_sessions[session.session_id] = (session, state)
        if hasattr(self.loop, "dispatcher") and self.loop.dispatcher:
            self.loop.dispatcher.active_mode = clean_mode
            self.loop.dispatcher.active_session_id = session.session_id

        # Persist session initial state & emit SESSION_STARTED
        self.session_store.save(session)
        try:
            self.event_stream.publish(
                Event.create(
                    session_id=session.session_id,
                    event_type=EventType.SESSION_STARTED,
                    payload={"mode": clean_mode, "workspace_path": str(self.workspace)},
                )
            )
        except Exception:
            pass
        return session.state

    def set_session_mode(self, session_id: str, mode: str) -> SessionState:
        """
        Formally updates active mode on SessionState, persists change, and emits STATE_CHANGE event.
        Raises ValueError if mode is invalid or session not found.
        """
        clean_mode = (mode or "").strip().upper()
        if not ModeRegistry.has(clean_mode):
            raise ValueError(f"Invalid mode '{mode}'. Mode must be registered in ModeRegistry.")

        if session_id in self._active_sessions:
            session, state = self._active_sessions[session_id]
        else:
            session = self.session_store.load(session_id)
            if session is None:
                raise ValueError(f"Session not found: {session_id}")
            state = AgentState()
            state.session_id = session_id
            state.messages = list(session.messages)
            self._active_sessions[session_id] = (session, state)

        old_mode = session.state.active_mode
        session.state.active_mode = clean_mode

        if hasattr(self.loop, "dispatcher") and self.loop.dispatcher:
            self.loop.dispatcher.active_mode = clean_mode
            self.loop.dispatcher.active_session_id = session_id

        self.session_store.save(session)

        try:
            self.event_stream.publish(
                Event.create(
                    session_id=session_id,
                    event_type=EventType.STATE_CHANGE,
                    payload={
                        "change_type": "mode_changed",
                        "old_mode": old_mode,
                        "new_mode": clean_mode,
                    },
                )
            )
        except Exception:
            pass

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
        Legacy on_event callbacks are adapted via temporary session-isolated EventStream subscription.
        """
        if session_id not in self._active_sessions:
            loaded = self.session_store.load(session_id)
            if loaded is None:
                raise ValueError(f"Session not found: {session_id}")
            state = AgentState()
            state.session_id = session_id
            state.messages = list(loaded.messages)
            self._active_sessions[session_id] = (loaded, state)

        session, state = self._active_sessions[session_id]
        state.session_id = session_id

        # Sync active mode on dispatcher before execution
        if hasattr(self.loop, "dispatcher") and self.loop.dispatcher:
            self.loop.dispatcher.active_mode = session.state.active_mode
            self.loop.dispatcher.active_session_id = session_id

        sub_handle = None
        if on_event:
            def legacy_adapter(evt: Event) -> None:
                agent_evt = AgentEvent.make(
                    evt.type.value,
                    str(evt.payload.get("message", evt.type.value)),
                    dict(evt.payload),
                )
                on_event(agent_evt)

            sub_handle = self.event_stream.subscribe(legacy_adapter, session_id=session_id)

        try:
            self.event_stream.publish(
                Event.create(
                    session_id=session_id,
                    event_type=EventType.MESSAGE_RECEIVED,
                    payload={"prompt": prompt},
                )
            )

            mode_used, output_text, success, status = self.router.route_and_execute(
                prompt, state=state, on_event=on_event
            )

            session.messages = list(state.messages)
            self.session_store.save(session)

            summary_text = output_text[:200] if output_text else ""
            ev_status_type = EventType.SESSION_COMPLETED if success else EventType.SESSION_FAILED
            if status == "cancelled":
                ev_status_type = EventType.SESSION_CANCELLED

            self.event_stream.publish(
                Event.create(
                    session_id=session_id,
                    event_type=ev_status_type,
                    payload={"status": status, "success": success, "summary": summary_text},
                )
            )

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
        finally:
            if sub_handle is not None:
                self.event_stream.unsubscribe(sub_handle)

    def cancel_execution(self, session_id: str) -> bool:
        if self.pending_approval_store:
            self.pending_approval_store.expire_session(session_id)
        if session_id in self._active_sessions:
            _, state = self._active_sessions[session_id]
            state.cancelled = True
            self.event_stream.publish(
                Event.create(
                    session_id=session_id,
                    event_type=EventType.SESSION_CANCELLED,
                    payload={"requested": True},
                )
            )
            return True
        return False

    def resolve_approval(
        self,
        request_id: str,
        approved: bool,
        session_id: Optional[str] = None,
    ) -> bool:
        """
        Formally resolves a pending approval request in PendingApprovalStore.
        Returns True if request existed and was PENDING; False otherwise.
        """
        if self.pending_approval_store:
            return self.pending_approval_store.resolve_approval(
                request_id,
                approved,
                session_id=session_id,
            )
        return False


    def close_session(self, session_id: str) -> None:
        if session_id in self._active_sessions:
            session, _ = self._active_sessions.pop(session_id)
            self.session_store.save(session)

    def get_session(self, session_id: str) -> Optional[SessionState]:
        if session_id in self._active_sessions:
            return self._active_sessions[session_id][0].state
        loaded = self.session_store.load(session_id)
        return loaded.state if loaded else None

    def list_sessions(self) -> List[str]:
        return self.session_store.list_ids()

    def check_connection(self) -> Dict[str, Any]:
        try:
            self.loop.model.check_connection()
            model_name = getattr(self.loop.model, "model", "configured model")
            return {"status": "ok", "model": model_name}
        except Exception as error:
            return {"status": "error", "error": str(error)}

    def fetch_web(self, url: str) -> str:
        res = self.loop.dispatcher.dispatch(
            "fetch_web",
            {"url": url, "purpose": "CLI connectivity check"},
            return_observation=True,
        )
        if res.success:
            return res.output
        raise RuntimeError(res.error or "Web fetch failed")

    def search_web(self, query: str) -> str:
        res = self.loop.dispatcher.dispatch(
            "search_web",
            {"query": query},
            return_observation=True,
        )
        if res.success:
            return res.output
        raise RuntimeError(res.error or "Web search failed")
