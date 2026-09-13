from dataclasses import dataclass, field
from enum import Enum
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
import uuid


class ApprovalState(str, Enum):
    CREATED = "CREATED"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class ApprovalTarget(str, Enum):
    ACTION = "ACTION"
    PLAN = "PLAN"


@dataclass
class PendingApproval:
    request_id: str
    target_type: ApprovalTarget = ApprovalTarget.ACTION
    target_name: str = ""
    details: Dict[str, Any] = field(default_factory=dict)
    session_id: str = ""
    status: ApprovalState = ApprovalState.CREATED
    approved: bool = False
    event: threading.Event = field(default_factory=threading.Event)

    def __init__(
        self,
        request_id: str,
        tool_name: Optional[str] = None,
        arguments: Optional[Dict[str, Any]] = None,
        session_id: str = "",
        status: ApprovalState = ApprovalState.CREATED,
        approved: bool = False,
        event: Optional[threading.Event] = None,
        target_type: ApprovalTarget = ApprovalTarget.ACTION,
        target_name: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.request_id = request_id
        self.session_id = session_id
        self.status = status
        self.approved = approved
        self.event = event if event is not None else threading.Event()
        self.target_type = target_type

        # Support both legacy (tool_name, arguments) and new (target_name, details)
        if target_name is not None:
            self.target_name = target_name
        elif tool_name is not None:
            self.target_name = tool_name
        else:
            self.target_name = ""

        if details is not None:
            self.details = details
        elif arguments is not None:
            self.details = arguments
        else:
            self.details = {}

    @property
    def tool_name(self) -> str:
        """Backwards compatibility for ACTION approvals."""
        return self.target_name

    @tool_name.setter
    def tool_name(self, value: str) -> None:
        self.target_name = value

    @property
    def arguments(self) -> Dict[str, Any]:
        """Backwards compatibility for ACTION approvals."""
        return self.details

    @arguments.setter
    def arguments(self, value: Dict[str, Any]) -> None:
        self.details = value


@dataclass(frozen=True)
class PlanApprovalResult:
    """
    Structured outcome of a PLAN approval request from PendingApprovalStore.
    Guarantees deterministic identity tracking (request_id, plan_id, session_id)
    and terminal state inspection (APPROVED, REJECTED, EXPIRED).
    """
    request_id: str
    plan_id: str
    session_id: str
    state: ApprovalState
    approved: bool

    @property
    def status(self) -> ApprovalState:
        """Alias for state."""
        return self.state

    def __bool__(self) -> bool:
        return self.approved

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, bool):
            return self.approved == other
        if isinstance(other, PlanApprovalResult):
            return (
                self.request_id == other.request_id
                and self.plan_id == other.plan_id
                and self.session_id == other.session_id
                and self.state == other.state
                and self.approved == other.approved
            )
        return False


class PendingApprovalStore:
    """
    Normative state manager for approval requests in ADA Core.
    Thread-safe storage, tracking PENDING approvals for PLAN and ACTION targets,
    event signaling, and fail-closed expirations.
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
        """Requests host approval for an individual ACTION (tool execution)."""
        request_id = f"appr_{uuid.uuid4().hex[:8]}"
        pending = PendingApproval(
            request_id=request_id,
            target_type=ApprovalTarget.ACTION,
            target_name=tool_name,
            details=arguments if isinstance(arguments, dict) else {},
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
                            "target_type": ApprovalTarget.ACTION.value,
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

    def request_plan_approval(
        self,
        plan_id: str,
        goal: str,
        target_paths: Union[Tuple[str, ...], List[str]] = (),
        steps_summary: Optional[List[Dict[str, Any]]] = None,
        session_id: str = "",
        timeout: Optional[float] = None,
    ) -> PlanApprovalResult:
        """Requests host approval for a StructuredPlan prior to execution."""
        request_id = f"appr_plan_{uuid.uuid4().hex[:8]}"
        plan_details = {
            "plan_id": plan_id,
            "goal": goal,
            "target_paths": list(target_paths),
            "steps_summary": list(steps_summary or []),
        }
        pending = PendingApproval(
            request_id=request_id,
            target_type=ApprovalTarget.PLAN,
            target_name=plan_id,
            details=plan_details,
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
                            "target_type": ApprovalTarget.PLAN.value,
                            "request_id": request_id,
                            "session_id": session_id,
                            "plan_id": plan_id,
                            "goal": goal,
                            "target_paths": list(target_paths),
                            "steps_summary": list(steps_summary or []),
                            "reason": f"Plan '{plan_id}' with goal '{goal}' requires host approval",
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
            final_status = pending.status
            final_approved = pending.approved
            self._pending.pop(request_id, None)

        return PlanApprovalResult(
            request_id=request_id,
            plan_id=plan_id,
            session_id=session_id,
            state=final_status,
            approved=final_approved,
        )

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

    def get_pending(self, request_id: str) -> Optional[PendingApproval]:
        with self._lock:
            return self._pending.get(request_id)

    def get_pending_requests(self, session_id: Optional[str] = None) -> List[PendingApproval]:
        with self._lock:
            if session_id is None:
                return list(self._pending.values())
            return [p for p in self._pending.values() if p.session_id == session_id]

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
