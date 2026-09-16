# type: ignore
"""
Phase 23: Governed Tool System Base Definitions for ADA 0.3.
Provides dataclasses and abstract base class for typed, governed tools.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class ToolCategory(str, Enum):
    """Categories for tool classification and policy enforcement."""
    READ_ONLY = "READ_ONLY"
    EXECUTION = "EXECUTION"


@dataclass(frozen=True)
class ToolRequest:
    """Typed request for a tool execution from reasoner."""
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolResult:
    """Structured, bounded result returned from tool execution."""
    tool_name: str
    success: bool
    output: str
    truncated: bool = False
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_observation_string(self) -> str:
        """Formats tool result as untrusted XML observation tag."""
        status_str = "SUCCESS" if self.success else f"FAILED: {self.error or 'Unknown error'}"
        trunc_str = " (truncated)" if self.truncated else ""
        return (
            f'<tool_observation tool="{self.tool_name}" status="{status_str}">\n'
            f"  {self.output}{trunc_str}\n"
            f"</tool_observation>"
        )


from ada.tools.definitions import (
    RuntimeRequirements,
    ToolApprovalRequirement,
    ToolCapability,
    ToolDefinition as CanonicalToolDefinition,
    ToolEffect,
    ToolRisk,
    get_canonical_tool_definition,
)


class ToolDefinition(CanonicalToolDefinition):
    """Legacy-compatible constructor for ToolDefinition in base.py."""

    def __new__(
        cls,
        name: str,
        description: str = "",
        input_schema: Optional[Dict[str, Any]] = None,
        capabilities: Any = frozenset(),
        effects: Any = frozenset(),
        risk: Any = ToolRisk.LOW,
        approval: Any = ToolApprovalRequirement.NEVER,
        runtime_requirements: Any = None,
        tags: Any = frozenset(),
        category: Any = None,
        argument_schema: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> CanonicalToolDefinition:
        schema = input_schema if input_schema is not None else (argument_schema or {})
        rr = runtime_requirements if runtime_requirements is not None else RuntimeRequirements()
        return CanonicalToolDefinition(
            name=name,
            description=description,
            input_schema=schema,
            capabilities=capabilities,
            effects=effects,
            risk=risk,
            approval=approval,
            runtime_requirements=rr,
            tags=tags,
        )


class BaseTool(ABC):
    """Abstract base class for all governed tools in ADA."""

    def __init__(self, definition: CanonicalToolDefinition) -> None:
        self.definition = definition

    @property
    def name(self) -> str:
        return self.definition.name

    @property
    def input_schema(self) -> Dict[str, Any]:
        return self.definition.argument_schema

    @property
    def is_mutating(self) -> bool:
        return self.definition.is_mutating

    @abstractmethod
    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        """Executes the tool with given request and context."""
        pass


class Tool(BaseTool):
    """Concrete Tool implementation for governed tools and legacy compatibility."""

    def __init__(
        self,
        name_or_def: Any = None,
        description: str = "",
        input_schema: Optional[Dict[str, Any]] = None,
        capability: Any = None,
        executor: Any = None,
        requires_approval: Any = None,
        category: ToolCategory = ToolCategory.READ_ONLY,
    ) -> None:
        if isinstance(name_or_def, CanonicalToolDefinition):
            super().__init__(definition=name_or_def)
            self._custom_executor = None
            self.capability = capability
            self.requires_approval = requires_approval
            self.category = category
        elif isinstance(name_or_def, str):
            canonical = get_canonical_tool_definition(name_or_def)
            if canonical is not None:
                tool_def = canonical
            else:
                tool_def = CanonicalToolDefinition(
                    name=name_or_def,
                    description=description,
                    input_schema=input_schema or {},
                )
            super().__init__(definition=tool_def)
            self._custom_executor = executor
            self.capability = capability
            self.requires_approval = requires_approval
            self.category = category
        else:
            if name_or_def is not None:
                super().__init__(definition=name_or_def)
            self._custom_executor = executor
            self.capability = capability
            self.requires_approval = requires_approval
            self.category = category

    @property
    def is_mutating(self) -> bool:
        return self.definition.is_mutating

    @property
    def schema(self) -> Dict[str, Any]:
        return self.definition.argument_schema

    @property
    def executor(self) -> Any:
        return self._custom_executor

    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        if self._custom_executor is not None and callable(self._custom_executor):
            res = self._custom_executor(**(request.arguments or {}))
            if isinstance(res, ToolResult):
                return res
            return ToolResult(tool_name=self.name, success=True, output=str(res))
        raise NotImplementedError("Tool execution not implemented.")
