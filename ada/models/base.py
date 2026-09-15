from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, Tuple, runtime_checkable

from ada.models.capabilities import ModelCapabilities


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ModelResponse:
    text: str = ""
    reasoning: Optional[str] = None
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: Optional[str] = None
    usage: Optional[dict[str, int]] = None
    raw: Any = None


@runtime_checkable
class ModelProvider(Protocol):
    """
    Protocol for model inference providers.
    Supports chat completion with tools, optional structured output (response_format),
    and connectivity health checks.
    """
    model: str

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> ModelResponse:
        ...

    def check_connection(self) -> None:
        ...


def get_model_capabilities(provider: Any) -> ModelCapabilities:
    """
    Safe accessor for provider capabilities.
    Returns provider.capabilities if present, or an unverified/unknown ModelCapabilities() instance.
    """
    caps = getattr(provider, "capabilities", None)
    if isinstance(caps, ModelCapabilities):
        return caps
    return ModelCapabilities()
