"""
ADA Security Authentication Module (Phase 12.5)
Defines Principal identity abstraction, AuthenticationResult, and AuthenticationProvider abstractions.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Any, Optional

class AuthenticationStatus(str, Enum):
    """Status of an authentication attempt."""
    AUTHENTICATED = "AUTHENTICATED"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    EXPIRED = "EXPIRED"
    UNSUPPORTED = "UNSUPPORTED"

@dataclass(frozen=True)
class Principal:
    """
    Immutable representation of an authenticated or unauthenticated identity.
    Does NOT contain tokens, passwords, handles, or secret objects.
    """
    principal_id: str
    auth_method: str = "anonymous"
    metadata: Dict[str, Any] = field(default_factory=dict)
    is_admin: bool = False

    def __post_init__(self) -> None:
        if not self.principal_id or not isinstance(self.principal_id, str):
            raise ValueError("principal_id must be a non-empty string")

    def to_dict(self) -> Dict[str, Any]:
        """Returns safe dictionary representation of Principal without secret fields."""
        return {
            "principal_id": self.principal_id,
            "auth_method": self.auth_method,
            "is_admin": self.is_admin,
            "metadata": dict(self.metadata),
        }

@dataclass(frozen=True)
class AuthenticationResult:
    """
    Structured outcome of an authentication attempt.
    """
    status: AuthenticationStatus
    principal: Optional[Principal] = None
    reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Returns safe dictionary representation of AuthenticationResult."""
        return {
            "status": self.status.value,
            "principal": self.principal.to_dict() if self.principal else None,
            "reason": self.reason,
        }

class AuthenticationProvider(ABC):
    """
    Abstract interface for authentication providers.
    Transport-agnostic credential validation.
    """

    @abstractmethod
    def authenticate(self, credentials: Dict[str, Any]) -> AuthenticationResult:
        """
        Authenticates incoming credentials.
        Returns AuthenticationResult.
        """
        pass

class DevelopmentAuthenticationProvider(AuthenticationProvider):
    """
    Development and test authentication provider.
    Uses controlled, synthetic in-memory token mapping.
    Never grants admin by default or from client request body headers.
    """

    def __init__(
        self,
        tokens: Optional[Dict[str, Principal]] = None,
        allow_anonymous: bool = True,
    ) -> None:
        self.allow_anonymous = allow_anonymous
        if tokens is not None:
            self._tokens = dict(tokens)
        else:
            # Default development synthetic tokens for test environments
            self._tokens = {
                "dev-token-a": Principal("user-a", auth_method="bearer"),
                "dev-token-b": Principal("user-b", auth_method="bearer"),
                "dev-token-admin": Principal("admin-user", auth_method="bearer", is_admin=True),
            }

    def authenticate(self, credentials: Dict[str, Any]) -> AuthenticationResult:
        if not isinstance(credentials, dict):
            return AuthenticationResult(
                status=AuthenticationStatus.UNAUTHENTICATED,
                reason="Invalid credentials format",
            )

        token = credentials.get("token") or credentials.get("authorization")
        if not token:
            if self.allow_anonymous:
                return AuthenticationResult(
                    status=AuthenticationStatus.AUTHENTICATED,
                    principal=Principal("dev-user", auth_method="anonymous"),
                )
            return AuthenticationResult(
                status=AuthenticationStatus.UNAUTHENTICATED,
                reason="No credentials provided",
            )

        token_str = str(token).strip()
        if token_str.startswith("Bearer "):
            token_str = token_str[7:].strip()

        if token_str in self._tokens:
            return AuthenticationResult(
                status=AuthenticationStatus.AUTHENTICATED,
                principal=self._tokens[token_str],
            )

        return AuthenticationResult(
            status=AuthenticationStatus.INVALID_CREDENTIALS,
            reason="Invalid credential token",
        )
