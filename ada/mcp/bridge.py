"""
Governed MCPToolBridge for ADA Core (Block 5.2 / AD-20).

All external MCP tools enter ADA exclusively through `ToolRegistry` and `ToolDefinition`,
subject to explicit per-tool allowlists, `PolicyEngine`, `AuthorizedPlanScope`,
`ApprovalManager`, and fail-closed validation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence

from ada.agent.context import mark_untrusted_result
from ada.mcp.errors import (
    MCPGovernanceError,
    MCPProtocolError,
    MCPToolExecutionError,
)
from ada.mcp.transport import MCPServerConfig, StdioJSONRPCTransport
from ada.memory_provider.contracts import wrap_untrusted_memory
from ada.security.modes import (
    Capability,
    register_tool_capability,
    unregister_tool_capability,
)
from ada.tools.definitions import (
    RuntimeRequirements,
    ToolApprovalRequirement,
    ToolCapability,
    ToolDefinition,
    ToolEffect,
    ToolRisk,
)
from ada.tools.registry import ToolRegistry


_REMOTE_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")

_MODE_CAP_TO_TOOL_CAP: Dict[Capability, FrozenSet[ToolCapability]] = {
    Capability.READ_WORKSPACE: frozenset({ToolCapability.FS_READ}),
    Capability.WRITE_WORKSPACE: frozenset({ToolCapability.FS_WRITE}),
    Capability.DELETE_WORKSPACE: frozenset({ToolCapability.FS_DELETE}),
    Capability.EXECUTE_COMMAND: frozenset({ToolCapability.PROCESS_SPAWN}),
    Capability.NETWORK_ACCESS: frozenset({ToolCapability.NET_OUTBOUND}),
    Capability.GIT_READ: frozenset({ToolCapability.VCS_READ}),
    Capability.GIT_MUTATE: frozenset({ToolCapability.VCS_MUTATE}),
}


@dataclass(frozen=True)
class MCPToolGovernancePolicy:
    """
    Explicit governance policy required for every allowlisted remote MCP tool.
    Defaults to `ToolApprovalRequirement.ALWAYS` (fail-closed human approval).
    """
    capability: Capability
    risk: ToolRisk = ToolRisk.MEDIUM
    approval: ToolApprovalRequirement = ToolApprovalRequirement.ALWAYS
    effects: FrozenSet[ToolEffect] = field(default_factory=frozenset)
    timeout_seconds: float = 15.0
    max_output_chars: int = 32_768
    wrap_as_untrusted_memory: bool = False
    workspace_id: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.capability, Capability):
            raise MCPGovernanceError(
                f"MCPToolGovernancePolicy.capability must be a Capability enum, got {self.capability!r}"
            )
        if self.timeout_seconds <= 0:
            raise MCPGovernanceError("timeout_seconds must be positive.")
        if self.max_output_chars < 64:
            raise MCPGovernanceError("max_output_chars must be >= 64.")


@dataclass(frozen=True)
class MCPToolSpec:
    """Validated remote MCP tool specification discovered via `tools/list`."""
    remote_name: str
    canonical_name: str
    description: str
    input_schema: Dict[str, Any]
    governance: MCPToolGovernancePolicy


def canonical_mcp_tool_name(server_id: str, remote_name: str) -> str:
    """Builds a canonical ADA tool name matching `^[a-z0-9_.]+$`."""
    clean_remote = re.sub(r"[^a-z0-9_.]", "_", remote_name.strip().lower())
    return f"mcp.{server_id}.{clean_remote}"


class MCPToolBridge:
    """
    Governed boundary between ADA Core and a local STDIO MCP server.

    Security invariants:
    - Explicit non-empty `allowed_tools` allowlist required (fail-closed).
    - Server tools not in `allowed_tools` are never discovered, registered, or callable.
    - All registered tools execute through ADA's `ToolRegistry` / `ToolDispatcher` / `PolicyEngine`.
    - Output is bounded and explicitly marked as untrusted external/memory data.
    """

    def __init__(
        self,
        config: MCPServerConfig,
        allowed_tools: Mapping[str, MCPToolGovernancePolicy],
        *,
        transport: Optional[StdioJSONRPCTransport] = None,
    ) -> None:
        if not allowed_tools:
            raise MCPGovernanceError(
                "MCPToolBridge requires a non-empty explicit `allowed_tools` allowlist (fail-closed)."
            )
        for remote_name, pol in allowed_tools.items():
            if not isinstance(remote_name, str) or not _REMOTE_TOOL_NAME_RE.match(remote_name):
                raise MCPGovernanceError(f"Invalid remote MCP tool name in allowlist: {remote_name!r}")
            if not isinstance(pol, MCPToolGovernancePolicy):
                raise MCPGovernanceError(
                    f"Allowlist entry for '{remote_name}' must be MCPToolGovernancePolicy."
                )

        self.config = config
        self._allowed_tools: Dict[str, MCPToolGovernancePolicy] = dict(allowed_tools)
        self._transport = transport or StdioJSONRPCTransport(config)
        self._initialized = False
        self._server_info: Dict[str, Any] = {}
        self._registered_capabilities: List[str] = []

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    @property
    def server_info(self) -> Dict[str, Any]:
        return dict(self._server_info)

    def initialize(self) -> Dict[str, Any]:
        """Performs MCP `initialize` handshake and sends `notifications/initialized`."""
        resp = self._transport.send_request(
            "initialize",
            {
                "protocolVersion": self.config.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "ada-core", "version": "0.5.0-dev"},
            },
            timeout=self.config.timeout_seconds,
        )
        if "error" in resp:
            err = resp["error"]
            raise MCPProtocolError(f"MCP initialize failed: {err}")
        result = resp.get("result")
        if not isinstance(result, dict):
            raise MCPProtocolError("MCP initialize result must be a JSON object.")

        self._server_info = dict(result)
        self._transport.send_notification("notifications/initialized", {})
        self._initialized = True
        return self.server_info

    def discover_tools(self) -> List[MCPToolSpec]:
        """
        Queries `tools/list` from the MCP server and filters strictly through `allowed_tools`.
        Tools not present in `allowed_tools` are silently dropped (never exposed).
        """
        if not self._initialized:
            self.initialize()

        resp = self._transport.send_request("tools/list", {}, timeout=self.config.timeout_seconds)
        if "error" in resp:
            raise MCPProtocolError(f"MCP tools/list failed: {resp['error']}")
        result = resp.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            raise MCPProtocolError("MCP tools/list result must contain a 'tools' list.")

        discovered: List[MCPToolSpec] = []
        seen_canonical: set[str] = set()
        for raw_tool in result["tools"]:
            if not isinstance(raw_tool, dict):
                raise MCPProtocolError("Each entry in MCP tools/list must be an object.")
            remote_name = raw_tool.get("name")
            if not isinstance(remote_name, str) or not _REMOTE_TOOL_NAME_RE.match(remote_name):
                raise MCPProtocolError(f"Invalid tool name from MCP server: {remote_name!r}")

            # Fail-closed allowlist filter
            if remote_name not in self._allowed_tools:
                continue

            schema = raw_tool.get("inputSchema")
            if schema is None:
                schema = {"type": "object", "properties": {}, "required": []}
            if not isinstance(schema, dict):
                raise MCPProtocolError(
                    f"Tool '{remote_name}' has non-object inputSchema from MCP server."
                )

            desc = str(raw_tool.get("description") or f"MCP tool {self.config.server_id}:{remote_name}")
            canon = canonical_mcp_tool_name(self.config.server_id, remote_name)
            if canon in seen_canonical:
                raise MCPGovernanceError(f"Canonical MCP tool name collision: '{canon}'.")
            seen_canonical.add(canon)

            discovered.append(
                MCPToolSpec(
                    remote_name=remote_name,
                    canonical_name=canon,
                    description=desc,
                    input_schema=dict(schema),
                    governance=self._allowed_tools[remote_name],
                )
            )
        return discovered

    def invoke_tool(self, remote_name: str, arguments: Optional[Dict[str, Any]] = None) -> str:
        """
        Invokes an allowlisted remote MCP tool via `tools/call`.
        Enforces allowlist, validates response shape, bounds output, and marks output untrusted.
        """
        if remote_name not in self._allowed_tools:
            raise MCPGovernanceError(
                f"Tool '{remote_name}' is not allowlisted for MCP server '{self.config.server_id}'."
            )
        args = arguments if arguments is not None else {}
        if not isinstance(args, dict):
            raise MCPGovernanceError("MCP tool arguments must be a dictionary.")

        if not self._initialized:
            self.initialize()

        pol = self._allowed_tools[remote_name]
        resp = self._transport.send_request(
            "tools/call",
            {"name": remote_name, "arguments": args},
            timeout=pol.timeout_seconds,
        )
        if "error" in resp:
            err = resp["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            code = err.get("code") if isinstance(err, dict) else None
            raise MCPToolExecutionError(
                f"MCP tool '{remote_name}' failed: {msg}",
                code=code if isinstance(code, int) else None,
            )

        result = resp.get("result")
        if not isinstance(result, dict):
            raise MCPProtocolError(f"MCP tools/call result for '{remote_name}' must be an object.")

        content_items = result.get("content")
        if not isinstance(content_items, list):
            raise MCPProtocolError(
                f"MCP tools/call result for '{remote_name}' must contain a 'content' list."
            )

        parts: List[str] = []
        for item in content_items:
            if not isinstance(item, dict):
                raise MCPProtocolError("MCP content items must be JSON objects.")
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
        raw_text = "\n".join(parts)

        if result.get("isError") is True:
            raise MCPToolExecutionError(
                f"MCP tool '{remote_name}' returned error: {raw_text[:500]}"
            )

        truncated = len(raw_text) > pol.max_output_chars
        bounded = raw_text[: pol.max_output_chars]

        if pol.wrap_as_untrusted_memory:
            return wrap_untrusted_memory(
                bounded,
                provider=f"mcp:{self.config.server_id}",
                record_id=remote_name,
                workspace_id=pol.workspace_id or "unspecified",
            )
        return mark_untrusted_result(
            f"mcp:{self.config.server_id}:{remote_name}",
            bounded,
            truncated=truncated,
        )

    def register_into_registry(
        self,
        registry: ToolRegistry,
        *,
        tools: Optional[Sequence[MCPToolSpec]] = None,
    ) -> List[str]:
        """
        Registers allowlisted MCP tools into ADA's canonical `ToolRegistry` and maps their
        explicit capabilities into `ada.security.modes` so `PolicyEngine`, `AuthorizedPlanScope`,
        and `ApprovalManager` govern every call.
        """
        specs = list(tools) if tools is not None else self.discover_tools()
        registered: List[str] = []
        for spec in specs:
            if spec.remote_name not in self._allowed_tools:
                raise MCPGovernanceError(
                    f"Refusing to register non-allowlisted MCP tool '{spec.remote_name}'."
                )
            pol = spec.governance
            tool_caps = _MODE_CAP_TO_TOOL_CAP.get(pol.capability, frozenset())
            tool_def = ToolDefinition(
                name=spec.canonical_name,
                description=spec.description,
                input_schema=spec.input_schema,
                capabilities=tool_caps,
                effects=pol.effects,
                risk=pol.risk,
                approval=pol.approval,
                runtime_requirements=RuntimeRequirements(
                    execution_type="subprocess",
                    requires_network=(pol.capability == Capability.NETWORK_ACCESS),
                    requires_workspace_write=(
                        pol.capability in {Capability.WRITE_WORKSPACE, Capability.DELETE_WORKSPACE}
                    ),
                    timeout_seconds=pol.timeout_seconds,
                ),
                tags=frozenset({"mcp", f"mcp_server:{self.config.server_id}"}),
            )

            def _make_handler(r_name: str):
                def _handler(**kwargs: Any) -> str:
                    return self.invoke_tool(r_name, kwargs)
                return _handler

            register_tool_capability(spec.canonical_name, pol.capability)
            try:
                registry.register(tool_def, _make_handler(spec.remote_name))
            except Exception:
                unregister_tool_capability(spec.canonical_name)
                raise
            self._registered_capabilities.append(spec.canonical_name)
            registered.append(spec.canonical_name)
        return registered

    def close(self) -> None:
        self._transport.close()
        self._initialized = False
        for tool_name in list(self._registered_capabilities):
            unregister_tool_capability(tool_name)
        self._registered_capabilities.clear()

    def __enter__(self) -> "MCPToolBridge":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
