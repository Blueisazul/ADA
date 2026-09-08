# type: ignore
"""
Phase 23: Tool Registry module for ADA 0.3.
Manages authorized tool definitions and prevents arbitrary tool registration by LLM.
"""

from typing import Any, Dict, List, Optional
from ada.tools.base import BaseTool, ToolDefinition


class ToolRegistryError(ValueError):
    """Base exception for registry errors."""
    pass


class DuplicateToolError(ToolRegistryError):
    """Raised when registering a tool name that already exists."""
    pass


class UnknownToolError(ToolRegistryError):
    """Raised when attempting to access an unregistered tool."""
    pass


class ToolRegistry:
    """
    Deny-by-default Tool Registry.
    Only tools explicitly registered by ADA core system are available.
    """

    def __init__(self) -> None:
        self._tools: Dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        """Registers a tool. Rejects duplicate tool names."""
        name = tool.definition.name.strip().lower()
        if name in self._tools:
            raise DuplicateToolError(f"Tool '{name}' is already registered in ToolRegistry.")
        self._tools[name] = tool

    def get(self, name: str) -> BaseTool:
        """Resolves tool by name. Raises UnknownToolError if tool is not registered."""
        name_clean = str(name).strip().lower()
        if name_clean not in self._tools:
            raise UnknownToolError(f"Tool '{name}' is not registered in ToolRegistry.")
        return self._tools[name_clean]

    def has(self, name: str) -> bool:
        """Checks if a tool is registered."""
        name_clean = str(name).strip().lower()
        return name_clean in self._tools

    def list_tools(self) -> List[ToolDefinition]:
        """Returns list of definitions for all registered tools."""
        return [tool.definition for tool in sorted(self._tools.values(), key=lambda t: t.definition.name)]

    def definitions(self) -> List[Dict[str, Any]]:
        """Returns list of dictionary definitions for compatibility with ToolDispatcher."""
        return [tool.definition.to_dict() for tool in sorted(self._tools.values(), key=lambda t: t.definition.name)]
