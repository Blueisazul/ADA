"""
Structured Errors for ADA Service Layer.
Defines error categories and sanitized error representations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class ServiceErrorCategory(str, Enum):
    """Categories for ADA service errors."""
    VALIDATION = "VALIDATION"
    POLICY = "POLICY"
    APPROVAL = "APPROVAL"
    EXECUTION = "EXECUTION"
    VERIFICATION = "VERIFICATION"
    SANDBOX = "SANDBOX"
    TIMEOUT = "TIMEOUT"
    CANCELLATION = "CANCELLATION"
    INTERNAL = "INTERNAL"

    @classmethod
    def from_str(cls, value: str) -> ServiceErrorCategory:
        """Parses a string into a ServiceErrorCategory enum value."""
        try:
            return cls(value.upper())
        except ValueError:
            return cls.INTERNAL


@dataclass(frozen=True)
class ServiceError:
    """
    Structured error container for ADA Service layer.
    Does NOT expose internal tracebacks to public clients.
    """
    code: str
    message: str
    category: ServiceErrorCategory
    request_id: str
    task_id: Optional[str] = None
    details: Optional[Dict[str, Any]] = None
    retryable: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Serializes ServiceError to a dictionary."""
        return {
            "code": self.code,
            "message": self.message,
            "category": self.category.value,
            "request_id": self.request_id,
            "task_id": self.task_id,
            "details": dict(self.details) if self.details else None,
            "retryable": self.retryable,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ServiceError:
        """Deserializes ServiceError from a dictionary."""
        return cls(
            code=data["code"],
            message=data["message"],
            category=ServiceErrorCategory.from_str(data["category"]),
            request_id=data["request_id"],
            task_id=data.get("task_id"),
            details=dict(data["details"]) if data.get("details") else None,
            retryable=data.get("retryable", False),
        )


class ServiceException(Exception):
    """Exception raised by ADAService containing a structured ServiceError."""

    def __init__(self, error: ServiceError):
        super().__init__(f"[{error.category.value}:{error.code}] {error.message}")
        self.error = error
