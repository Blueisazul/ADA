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


@dataclass(frozen=True)
class ToolDefinition:
    """Formal metadata definition of an available tool."""
    name: str
    description: str
    category: ToolCategory
    argument_schema: Dict[str, Any] = field(default_factory=dict)

    @property
    def parameters(self) -> Dict[str, Any]:
        return self.argument_schema

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "category": self.category.value if isinstance(self.category, Enum) else str(self.category),
            "parameters": self.argument_schema,
        }


class BaseTool(ABC):
    """Abstract base class for all governed tools in ADA."""

    def __init__(self, definition: ToolDefinition) -> None:
        self.definition = definition

    @property
    def name(self) -> str:
        return self.definition.name

    @property
    def input_schema(self) -> Dict[str, Any]:
        return self.definition.argument_schema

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
        if isinstance(name_or_def, ToolDefinition):
            super().__init__(definition=name_or_def)
            self._custom_executor = None
        elif isinstance(name_or_def, str):
            tool_def = ToolDefinition(
                name=name_or_def,
                description=description,
                category=category,
                argument_schema=input_schema or {},
            )
            super().__init__(definition=tool_def)
            self._custom_executor = executor
            self.capability = capability
            self.requires_approval = requires_approval
        else:
            if name_or_def is not None:
                super().__init__(definition=name_or_def)
            self._custom_executor = executor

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
