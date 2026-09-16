# type: ignore
"""
Canonical Tool Registry for ADA 0.5-C.
Manages authorized tool definitions and their execution handlers.
Decoupled from execution runtimes, authorization, and policy engines.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Union

from ada.tools.base import BaseTool
from ada.tools.definitions import ToolDefinition

TOOL_NAME_REGEX = re.compile(r"^[a-z0-9_.]+$")


class ToolRegistryError(ValueError):
    """Base exception for registry errors."""
    pass


class DuplicateToolError(ToolRegistryError):
    """Raised when registering a tool name that already exists."""
    pass


class UnknownToolError(ToolRegistryError):
    """Raised when attempting to access an unregistered tool."""
    pass


class RegistryFrozenError(ToolRegistryError):
    """Raised when attempting to register a tool into a frozen registry."""
    pass


class InvalidToolNameError(ToolRegistryError):
    """Raised when a tool name is invalid according to canonical naming rules."""
    pass


def _validate_tool_name(name: Any) -> str:
    if not isinstance(name, str):
        raise InvalidToolNameError(f"Tool name must be a string, got {type(name).__name__}")
    if not TOOL_NAME_REGEX.match(name):
        raise InvalidToolNameError(
            f"Invalid canonical tool name '{name}'. Must match ^[a-z0-9_.]+$ (lowercase, no whitespace or special characters)."
        )
    return name


class ToolRegistry:
    """
    Canonical, deterministic Tool Registry for ADA 0.5-C.
    Catalogs validated ToolDefinitions and their execution handlers.

    INVARIANTS:
    - Pure metadata & handler catalog: DOES NOT authorize, DOES NOT execute.
    - Single canonical identity: registry_key == definition.name.
    - Immutable post-bootstrap: freeze() locks registrations permanently.
    - Strict boundary: legacy get() only returns original BaseTool instances.
    """

    def __init__(self) -> None:
        self._definitions: Dict[str, ToolDefinition] = {}
        self._handlers: Dict[str, Any] = {}
        self._frozen: bool = False
        self._legacy_tools: Dict[str, BaseTool] = {}

    def register(
        self,
        definition: Union[ToolDefinition, BaseTool],
        handler: Optional[Any] = None,
    ) -> None:
        """
        Registers a tool definition and handler (canonical),
        or a BaseTool instance (legacy compatibility overload).

        Rejects:
        - Registrations when frozen -> RegistryFrozenError
        - Duplicate names -> DuplicateToolError
        - Invalid tool names -> InvalidToolNameError
        - None handler in canonical mode -> ValueError
        - None definition or incorrect types -> TypeError
        """
        if self._frozen:
            raise RegistryFrozenError("Cannot register tool: ToolRegistry is frozen.")

        if isinstance(definition, BaseTool):
            tool = definition
            tool_def = getattr(tool, "definition", None)
            if tool_def is None or not hasattr(tool_def, "name"):
                raise ValueError("BaseTool must have a definition with a name.")

            tool_name = tool_def.name
            _validate_tool_name(tool_name)

            if tool_name in self._definitions:
                raise DuplicateToolError(f"Tool '{tool_name}' is already registered in ToolRegistry.")

            legacy_handler = getattr(tool, "executor", None) or getattr(tool, "execute", tool)

            self._definitions[tool_name] = tool_def
            self._handlers[tool_name] = legacy_handler
            self._legacy_tools[tool_name] = tool

        elif isinstance(definition, ToolDefinition):
            if handler is None:
                raise ValueError("handler cannot be None for canonical ToolDefinition registration.")

            tool_name = definition.name
            _validate_tool_name(tool_name)

            if tool_name in self._definitions:
                raise DuplicateToolError(f"Tool '{tool_name}' is already registered in ToolRegistry.")

            self._definitions[tool_name] = definition
            self._handlers[tool_name] = handler

        else:
            raise TypeError(
                f"Expected ToolDefinition or BaseTool, got {type(definition).__name__}"
            )

    def get_definition(self, name: str) -> ToolDefinition:
        """
        Returns the canonical ToolDefinition for the given tool name.
        Raises UnknownToolError if the tool is not registered.
        """
        if name is None:
            raise UnknownToolError("Tool name cannot be None.")
        name_clean = str(name).strip().lower()
        if not name_clean or not TOOL_NAME_REGEX.match(name_clean) or name_clean not in self._definitions:
            raise UnknownToolError(f"Tool '{name}' is not registered in ToolRegistry.")
        return self._definitions[name_clean]

    def get_handler(self, name: str) -> Any:
        """
        Returns the execution handler for the given tool name.
        Raises UnknownToolError if the tool is not registered.
        """
        if name is None:
            raise UnknownToolError("Tool name cannot be None.")
        name_clean = str(name).strip().lower()
        if not name_clean or not TOOL_NAME_REGEX.match(name_clean) or name_clean not in self._handlers:
            raise UnknownToolError(f"Tool '{name}' is not registered in ToolRegistry.")
        return self._handlers[name_clean]

    def has(self, name: str) -> bool:
        """
        Returns True if the tool name is registered, False otherwise.
        Fail-closed: returns False for empty or invalid names.
        """
        if name is None:
            return False
        name_clean = str(name).strip().lower()
        if not name_clean or not TOOL_NAME_REGEX.match(name_clean):
            return False
        return name_clean in self._definitions

    def list_definitions(self) -> List[ToolDefinition]:
        """
        Returns a brand new list containing all registered ToolDefinitions,
        sorted lexicographically by definition.name.
        Never exposes the internal dictionary.
        """
        return [self._definitions[k] for k in sorted(self._definitions.keys())]

    def freeze(self) -> None:
        """
        Irreversibly freezes the registry against further registrations.
        Idempotent.
        """
        self._frozen = True

    @property
    def is_frozen(self) -> bool:
        """Returns True if the registry is frozen, False otherwise."""
        return self._frozen

    # --- Legacy Compatibility Methods ---

    def get(self, name: str) -> BaseTool:
        """
        Legacy lookup: returns the original BaseTool instance.
        ONLY succeeds if the tool was registered via legacy register(BaseTool).
        Raises UnknownToolError if absent or if registered via canonical-only API.
        """
        if name is None:
            raise UnknownToolError("Tool name cannot be None.")
        name_clean = str(name).strip().lower()
        if not name_clean or not TOOL_NAME_REGEX.match(name_clean) or name_clean not in self._legacy_tools:
            raise UnknownToolError(f"Tool '{name}' is not registered as a legacy BaseTool in ToolRegistry.")
        return self._legacy_tools[name_clean]

    def list_tools(self) -> List[ToolDefinition]:
        """Legacy alias: returns list_definitions()."""
        return self.list_definitions()

    def definitions(self) -> List[Dict[str, Any]]:
        """Legacy compatibility method: returns serialized dictionaries for ToolDispatcher."""
        return [defn.to_dict() for defn in self.list_definitions()]


__all__ = [
    "TOOL_NAME_REGEX",
    "ToolRegistryError",
    "DuplicateToolError",
    "UnknownToolError",
    "RegistryFrozenError",
    "InvalidToolNameError",
    "ToolRegistry",
]
