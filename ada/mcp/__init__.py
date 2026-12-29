"""Public exports for ADA Core governed MCPToolBridge (Block 5.2 / AD-20)."""

from ada.mcp.bridge import (
    MCPToolBridge,
    MCPToolGovernancePolicy,
    MCPToolSpec,
    canonical_mcp_tool_name,
)
from ada.mcp.errors import (
    MCPError,
    MCPGovernanceError,
    MCPMessageTooLargeError,
    MCPProtocolError,
    MCPServerUnavailableError,
    MCPTimeoutError,
    MCPToolExecutionError,
)
from ada.mcp.transport import (
    DEFAULT_MAX_MESSAGE_BYTES,
    MCPServerConfig,
    StdioJSONRPCTransport,
)

__all__ = [
    "DEFAULT_MAX_MESSAGE_BYTES",
    "MCPError",
    "MCPGovernanceError",
    "MCPMessageTooLargeError",
    "MCPProtocolError",
    "MCPServerConfig",
    "MCPServerUnavailableError",
    "MCPTimeoutError",
    "MCPToolBridge",
    "MCPToolExecutionError",
    "MCPToolGovernancePolicy",
    "MCPToolSpec",
    "StdioJSONRPCTransport",
    "canonical_mcp_tool_name",
]
