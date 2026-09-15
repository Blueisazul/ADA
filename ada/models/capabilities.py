"""
Model capabilities specification for ADA 0.5-B Unified Model Layer.
Provides immutable, tri-state capability tracking (True / False / None).
Enforces fail-closed semantics: unknown (None) is never treated as guaranteed support.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class ModelCapabilities:
    """
    Tracks capabilities of an underlying LLM model/engine.
    Tri-state boolean fields:
      - True: Explicitly verified / guaranteed to be supported.
      - False: Explicitly verified / known to be unsupported.
      - None: Unknown / unverified (must be treated as NOT guaranteed under fail-closed rules).
    """

    context_window: Optional[int] = None
    tool_calling: Optional[bool] = None
    structured_output: Optional[bool] = None
    streaming: Optional[bool] = None
    vision: Optional[bool] = None
    reasoning: Optional[bool] = None

    def supports_tools_guaranteed(self) -> bool:
        """Returns True ONLY if tool calling is explicitly verified/guaranteed."""
        return self.tool_calling is True

    def supports_structured_output_guaranteed(self) -> bool:
        """Returns True ONLY if structured output (JSON mode) is explicitly verified/guaranteed."""
        return self.structured_output is True

    def supports_streaming_guaranteed(self) -> bool:
        """Returns True ONLY if streaming is explicitly verified/guaranteed."""
        return self.streaming is True

    def supports_vision_guaranteed(self) -> bool:
        """Returns True ONLY if vision is explicitly verified/guaranteed."""
        return self.vision is True

    def supports_reasoning_guaranteed(self) -> bool:
        """Returns True ONLY if reasoning tokens are explicitly verified/guaranteed."""
        return self.reasoning is True

    def with_overrides(
        self,
        context_window: Optional[int] = None,
        tool_calling: Optional[bool] = None,
        structured_output: Optional[bool] = None,
        streaming: Optional[bool] = None,
        vision: Optional[bool] = None,
        reasoning: Optional[bool] = None,
    ) -> ModelCapabilities:
        """Returns a copy with specified capabilities updated."""
        changes: Dict[str, Any] = {}
        if context_window is not None:
            changes["context_window"] = context_window
        if tool_calling is not None:
            changes["tool_calling"] = tool_calling
        if structured_output is not None:
            changes["structured_output"] = structured_output
        if streaming is not None:
            changes["streaming"] = streaming
        if vision is not None:
            changes["vision"] = vision
        if reasoning is not None:
            changes["reasoning"] = reasoning
        return replace(self, **changes)

    def to_dict(self) -> Dict[str, Any]:
        """Serializes capabilities to a dictionary representation."""
        return {
            "context_window": self.context_window,
            "tool_calling": self.tool_calling,
            "structured_output": self.structured_output,
            "streaming": self.streaming,
            "vision": self.vision,
            "reasoning": self.reasoning,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ModelCapabilities:
        """Deserializes capabilities from a dictionary representation."""
        if not isinstance(data, dict):
            return cls()
        return cls(
            context_window=data.get("context_window"),
            tool_calling=data.get("tool_calling"),
            structured_output=data.get("structured_output"),
            streaming=data.get("streaming"),
            vision=data.get("vision"),
            reasoning=data.get("reasoning"),
        )
