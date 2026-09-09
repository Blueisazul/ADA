"""
Session Models for ADA.
Wraps canonical SessionState to maintain 100% backward compatibility with existing callers.
"""

from typing import Any, Dict, List, Optional
from ada.domain.session import SessionState


class Session:
    """Compatibility wrapper delegating to canonical SessionState."""

    def __init__(
        self,
        session_id: str,
        messages: Optional[List[Dict[str, Any]]] = None,
        state: Optional[SessionState] = None,
        workspace_path: str = "",
    ) -> None:
        if state is not None:
            self._state = state
        else:
            self._state = SessionState(session_id=session_id, workspace_path=workspace_path, messages=messages)

    @property
    def session_id(self) -> str:
        return self._state.session_id

    @property
    def messages(self) -> List[Dict[str, Any]]:
        return self._state.messages

    @messages.setter
    def messages(self, value: List[Dict[str, Any]]) -> None:
        self._state.messages = list(value or [])

    @property
    def state(self) -> SessionState:
        return self._state

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Session):
            return False
        return self.session_id == other.session_id and self.messages == other.messages

    def __repr__(self) -> str:
        return f"Session(session_id={self.session_id!r}, messages={self.messages!r})"
