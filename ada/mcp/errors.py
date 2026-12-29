"""Typed error hierarchy for ADA's governed MCPToolBridge (Block 5.2 / AD-20)."""

from __future__ import annotations

from typing import Optional


class MCPError(RuntimeError):
    """Base exception for all MCP transport, protocol, and governance errors."""


class MCPProtocolError(MCPError):
    """Raised when an MCP server emits malformed, unexpected, or invalid JSON-RPC 2.0 frames."""


class MCPTimeoutError(MCPError):
    """Raised when an MCP request exceeds its configured timeout and the subprocess is terminated."""


class MCPMessageTooLargeError(MCPError):
    """Raised when an incoming or outgoing JSON-RPC message exceeds `max_message_bytes`."""


class MCPServerUnavailableError(MCPError):
    """Raised when the configured MCP server binary cannot be started or exits unexpectedly."""


class MCPToolExecutionError(MCPError):
    """Raised when a remote MCP tool returns a JSON-RPC error or `isError: true` payload."""

    def __init__(self, message: str, *, code: Optional[int] = None) -> None:
        super().__init__(message)
        self.code = code


class MCPGovernanceError(MCPError):
    """Raised fail-closed when an MCP server or tool violates ADA governance/allowlist rules."""
