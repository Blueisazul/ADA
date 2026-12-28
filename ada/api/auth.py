"""
Authentication and bind-safety helpers for ADA Developer Studio API (Phase 2.2).
Reuses ada.security.auth contracts with constant-time bearer token validation
and fail-closed enforcement on non-loopback binds.
"""

from __future__ import annotations

import hmac
from typing import Any, Dict, Optional

from ada.security.auth import (
    AuthenticationProvider,
    AuthenticationResult,
    AuthenticationStatus,
    Principal,
)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class StudioTokenAuthProvider(AuthenticationProvider):
    """
    Constant-time Bearer token authentication provider for Developer Studio.
    Fail-closed by default unless `allow_anonymous=True` is explicitly set for
    local loopback-only development.
    """

    def __init__(
        self,
        tokens: Optional[Dict[str, Principal]] = None,
        allow_anonymous: bool = False,
    ) -> None:
        self._tokens: Dict[str, Principal] = dict(tokens or {})
        self.allow_anonymous = allow_anonymous

    @classmethod
    def from_single_token(
        cls,
        token: str,
        principal_id: str = "studio-owner",
        is_admin: bool = True,
    ) -> StudioTokenAuthProvider:
        clean = (token or "").strip()
        if not clean:
            raise ValueError("Studio token must be a non-empty string")
        return cls(
            tokens={
                clean: Principal(
                    principal_id=principal_id,
                    auth_method="bearer",
                    is_admin=is_admin,
                )
            },
            allow_anonymous=False,
        )

    def authenticate(self, credentials: Dict[str, Any]) -> AuthenticationResult:
        if not isinstance(credentials, dict):
            return AuthenticationResult(
                status=AuthenticationStatus.UNAUTHENTICATED,
                reason="Invalid credentials format",
            )

        raw = credentials.get("token") or credentials.get("authorization") or ""
        token_str = str(raw).strip()
        if token_str.lower().startswith("bearer "):
            token_str = token_str[7:].strip()

        if not token_str:
            if self.allow_anonymous:
                return AuthenticationResult(
                    status=AuthenticationStatus.AUTHENTICATED,
                    principal=Principal(principal_id="local-loopback-user", auth_method="anonymous"),
                )
            return AuthenticationResult(
                status=AuthenticationStatus.UNAUTHENTICATED,
                reason="Missing Bearer token",
            )

        for expected_token, principal in self._tokens.items():
            if hmac.compare_digest(token_str, expected_token):
                return AuthenticationResult(
                    status=AuthenticationStatus.AUTHENTICATED,
                    principal=principal,
                )

        return AuthenticationResult(
            status=AuthenticationStatus.INVALID_CREDENTIALS,
            reason="Invalid Bearer token",
        )


def is_loopback_host(host: str) -> bool:
    return (host or "").strip().lower() in LOOPBACK_HOSTS


def assert_safe_bind(host: str, auth_provider: AuthenticationProvider) -> None:
    """
    Fail-closed guard: refuses to bind Developer Studio to a non-loopback address
    when anonymous access is enabled or no token is configured.
    """
    if is_loopback_host(host):
        return
    if getattr(auth_provider, "allow_anonymous", False):
        raise ValueError(
            f"Refusing to bind Developer Studio to non-loopback host '{host}' with anonymous access enabled. "
            "Configure an explicit studio token (--studio-token or ADA_STUDIO_TOKEN)."
        )
    tokens = getattr(auth_provider, "_tokens", None)
    if tokens is not None and len(tokens) == 0:
        raise ValueError(
            f"Refusing to bind Developer Studio to non-loopback host '{host}' without configured authentication tokens."
        )
