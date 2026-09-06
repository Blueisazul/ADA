"""
ADA Security Authorization Module (Phase 12.5)
Defines Actions, Resources, AuthorizationDecision, and AuthorizationPolicy.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Dict, Any
from ada.security.auth import Principal

class Action(str, Enum):
    """Explicit actions subject to authorization."""
    REQUEST_CREATE = "REQUEST_CREATE"
    REQUEST_READ = "REQUEST_READ"
    REQUEST_EVENTS_READ = "REQUEST_EVENTS_READ"
    REQUEST_RESULT_READ = "REQUEST_RESULT_READ"
    REQUEST_CANCEL = "REQUEST_CANCEL"

class Resource(str, Enum):
    """Explicit resource types subject to authorization."""
    REQUEST = "request"
    EVENTS = "events"
    RESULT = "result"

class AuthorizationDecisionCode(str, Enum):
    """Authorization decision outcome code."""
    ALLOW = "ALLOW"
    DENY = "DENY"

@dataclass(frozen=True)
class AuthorizationDecision:
    """
    Structured authorization decision outcome.
    """
    allowed: bool
    code: AuthorizationDecisionCode
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "code": self.code.value,
            "reason": self.reason,
        }

class AuthorizationPolicy:
    """
    Decoupled authorization policy evaluating principal rights over resources.
    Enforces strict ownership checks and explicit administrative overrides.
    """

    def __init__(self, allow_anonymous_create: bool = False) -> None:
        self.allow_anonymous_create = allow_anonymous_create

    def authorize(
        self,
        principal: Optional[Principal],
        action: Action | str,
        resource: Resource | str,
        resource_owner_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> AuthorizationDecision:
        act_val = action.value if isinstance(action, Enum) else str(action)
        res_val = resource.value if isinstance(resource, Enum) else str(resource)

        if principal is None:
            return AuthorizationDecision(
                allowed=False,
                code=AuthorizationDecisionCode.DENY,
                reason="Unauthenticated: Principal is missing",
            )

        # Admin override
        if principal.is_admin:
            return AuthorizationDecision(
                allowed=True,
                code=AuthorizationDecisionCode.ALLOW,
                reason="Access granted: Administrative override",
            )

        # Handle request creation
        if act_val == Action.REQUEST_CREATE.value:
            if principal.principal_id != "anonymous" or self.allow_anonymous_create:
                return AuthorizationDecision(
                    allowed=True,
                    code=AuthorizationDecisionCode.ALLOW,
                    reason="Access granted: Request creation permitted",
                )
            return AuthorizationDecision(
                allowed=False,
                code=AuthorizationDecisionCode.DENY,
                reason="Access denied: Anonymous request creation disabled",
            )

        # Handle resource reading/cancellation (Ownership enforcement)
        if act_val in (
            Action.REQUEST_READ.value,
            Action.REQUEST_EVENTS_READ.value,
            Action.REQUEST_RESULT_READ.value,
            Action.REQUEST_CANCEL.value,
        ):
            if resource_owner_id is None:
                # Legacy or unowned request
                return AuthorizationDecision(
                    allowed=True,
                    code=AuthorizationDecisionCode.ALLOW,
                    reason="Access granted: Resource has no specified owner",
                )

            if principal.principal_id == resource_owner_id:
                return AuthorizationDecision(
                    allowed=True,
                    code=AuthorizationDecisionCode.ALLOW,
                    reason="Access granted: Resource ownership verified",
                )

            return AuthorizationDecision(
                allowed=False,
                code=AuthorizationDecisionCode.DENY,
                reason=f"Access denied: Principal '{principal.principal_id}' does not own resource owned by '{resource_owner_id}'",
            )

        return AuthorizationDecision(
            allowed=False,
            code=AuthorizationDecisionCode.DENY,
            reason=f"Access denied: Unknown action '{act_val}'",
        )
