"""
ADA 0.4 Event Model DTO.
Defines immutable Event structure carrying primitive/serializable payloads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional
import uuid

from ada.events.types import EventType


@dataclass(frozen=True)
class Event:
    """Immutable event payload published through EventStream."""
    event_id: str
    session_id: str
    type: EventType
    payload: Mapping[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=lambda: datetime.now(timezone.utc).timestamp())

    @classmethod
    def create(
        cls,
        session_id: str,
        event_type: EventType,
        payload: Optional[Mapping[str, Any]] = None,
        event_id: Optional[str] = None,
    ) -> Event:
        """Factory method to create a frozen Event instance."""
        eid = event_id or f"evt_{uuid.uuid4().hex[:12]}"
        clean_payload = dict(payload or {})
        return cls(
            event_id=eid,
            session_id=session_id or "",
            type=event_type,
            payload=clean_payload,
        )
