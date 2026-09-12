from dataclasses import dataclass, field
from enum import Enum
import threading
from typing import Any, Callable, Dict, Optional
import uuid


class ApprovalState(str, Enum):
    CREATED = "CREATED"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


@dataclass
class PendingApproval:
    request_id: str
    tool_name: str
    arguments: Dict[str, Any]
    session_id: str = ""
    status: ApprovalState = ApprovalState.CREATED
    approved: bool = False
    event: threading.Event = field(default_factory=threading.Event)


class PendingApprovalStore:
    """
    Normative state manager for approval requests in ADA Core.
    Thread-safe storage, tracking PENDING approvals, event signaling, and fail-closed expirations.
    Sole authority for approval state in ADA Core.
    """

    def __init__(
        self,
        event_stream: Optional[Any] = None,
        default_timeout: float = 120.0,
    ) -> None:
        self.event_stream = event_stream
        self.default_timeout = default_timeout
        self._lock = threading.Lock()
        self._pending: Dict[str, PendingApproval] = {}

    def request_approval(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        session_id: str = "",
        timeout: Optional[float] = None,
    ) -> bool:
        request_id = f"appr_{uuid.uuid4().hex[:8]}"
        pending = PendingApproval(
            request_id=request_id,
            tool_name=tool_name,
            arguments=arguments,
            session_id=session_id,
            status=ApprovalState.PENDING,
        )

        with self._lock:
            self._pending[request_id] = pending

        if self.event_stream:
            try:
                from ada.events.models import Event
                from ada.events.types import EventType

                self.event_stream.publish(
                    Event.create(
                        session_id=session_id,
                        event_type=EventType.STATE_CHANGE,
                        payload={
                            "change_type": "approval_requested",
                            "request_id": request_id,
                            "session_id": session_id,
                            "tool_name": tool_name,
                            "arguments": arguments,
                            "reason": f"Capability/Tool '{tool_name}' requires host approval",
                        },
                    )
                )
            except Exception:
                pass

        eff_timeout = self.default_timeout if timeout is None else timeout
        signaled = pending.event.wait(timeout=eff_timeout)

        with self._lock:
            if not signaled and pending.status == ApprovalState.PENDING:
                pending.status = ApprovalState.EXPIRED
                pending.approved = False
            self._pending.pop(request_id, None)

        return pending.approved

    def resolve_approval(
        self,
        request_id: str,
        approved: bool,
        session_id: Optional[str] = None,
    ) -> bool:
        with self._lock:
            pending = self._pending.get(request_id)
            if pending is None or pending.status != ApprovalState.PENDING:
                return False

            # Session cross-authorization check (F6)
            if session_id is not None and pending.session_id and session_id != pending.session_id:
                return False

            if approved:
                pending.status = ApprovalState.APPROVED
                pending.approved = True
            else:
                pending.status = ApprovalState.REJECTED
                pending.approved = False

            pending.event.set()
            return True

    def expire_session(self, session_id: str) -> int:
        """Expires all PENDING approvals belonging to session_id, leaving other sessions intact."""
        expired_count = 0
        with self._lock:
            for req_id, pending in list(self._pending.items()):
                if pending.session_id == session_id and pending.status == ApprovalState.PENDING:
                    pending.status = ApprovalState.EXPIRED
                    pending.approved = False
                    pending.event.set()
                    self._pending.pop(req_id, None)
                    expired_count += 1
        return expired_count

    def expire_all(self) -> None:
        with self._lock:
            for pending in list(self._pending.values()):
                if pending.status == ApprovalState.PENDING:
                    pending.status = ApprovalState.EXPIRED
                    pending.approved = False
                    pending.event.set()
            self._pending.clear()

    def get_pending_count(self) -> int:
        with self._lock:
            return len(self._pending)


class ApprovalManager:
    """
    Unified facade adapter for ToolDispatcher delegating exclusively to PendingApprovalStore.
    Maintains zero independent approval state: PendingApprovalStore is the sole authority.
    """

    def __init__(
        self,
        callback: Optional[Callable[..., bool]] = None,
        store: Optional[PendingApprovalStore] = None,
    ) -> None:
        self.store = store
        self.callback = callback

    def request(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        session_id: str = "",
    ) -> bool:
        if self.store is not None:
            return self.store.request_approval(
                tool_name=tool_name,
                arguments=arguments if isinstance(arguments, dict) else {},
                session_id=session_id,
            )
        if self.callback is not None:
            try:
                return bool(self.callback(tool_name, arguments, session_id=session_id))
            except TypeError:
                try:
                    return bool(self.callback(tool_name, arguments))
                except TypeError:
                    return bool(self.callback(f"Approve {tool_name} with {arguments}?"))
        return False
