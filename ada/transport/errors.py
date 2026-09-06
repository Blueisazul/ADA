"""
ADA Transport Layer Errors
Defines transport-specific error codes and exception classes.
"""

from typing import Dict, Any, Optional

class TransportErrorCode:
    INVALID_REQUEST = "INVALID_REQUEST"
    MALFORMED_JSON = "MALFORMED_JSON"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    INVALID_TRANSPORT_REQUEST = "INVALID_TRANSPORT_REQUEST"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    REQUEST_NOT_FOUND = "REQUEST_NOT_FOUND"
    INTERNAL_TRANSPORT_ERROR = "INTERNAL_TRANSPORT_ERROR"

class TransportError(Exception):
    """Exception raised for transport-level failures."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        """Converts TransportError to a clean, sanitized JSON-serializable dictionary."""
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "status_code": self.status_code,
                "details": self.details,
            }
        }
