from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Protocol, Tuple, runtime_checkable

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


@dataclass(frozen=True)
class StreamChunk:
    """Incremental chunk emitted by streaming-capable ModelProviders."""
    text_delta: str = ""
    reasoning_delta: str = ""
    done: bool = False
    response: Optional[ModelResponse] = None


def stream_completion(
    provider: Any,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    response_format: dict[str, Any] | None = None,
    on_chunk: Optional[Callable[[StreamChunk], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> ModelResponse:
    """
    Executes a streaming completion if the provider implements `complete_stream`,
    otherwise falls back transparently to `complete()` for full backward compatibility.
    """
    from unittest.mock import Base as _MockBase

    is_mock = isinstance(provider, _MockBase)
    stream_fn = (
        provider.__dict__.get("complete_stream")
        if is_mock
        else getattr(provider, "complete_stream", None)
    )
    if callable(stream_fn):
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        final_response: Optional[ModelResponse] = None
        try:
            iterator = stream_fn(messages, tools=tools, response_format=response_format)
        except TypeError:
            iterator = stream_fn(messages, tools=tools)
        for chunk in iterator:
            if should_cancel and should_cancel():
                break
            if chunk.text_delta:
                text_parts.append(chunk.text_delta)
            if chunk.reasoning_delta:
                reasoning_parts.append(chunk.reasoning_delta)
            if on_chunk is not None and (chunk.text_delta or chunk.reasoning_delta or chunk.done):
                on_chunk(chunk)
            if chunk.response is not None:
                final_response = chunk.response
        if final_response is not None:
            return final_response
        return ModelResponse(
            text="".join(text_parts),
            reasoning="".join(reasoning_parts) or None,
            tool_calls=(),
            finish_reason="cancelled" if (should_cancel and should_cancel()) else "stop",
        )

    # Fallback to synchronous complete()
    try:
        if response_format is not None:
            response = provider.complete(messages, tools=tools, response_format=response_format)
        else:
            response = provider.complete(messages, tools)
    except TypeError:
        response = provider.complete(messages, tools or [])

    if on_chunk is not None and response is not None:
        if response.text or response.reasoning:
            on_chunk(
                StreamChunk(
                    text_delta=response.text or "",
                    reasoning_delta=response.reasoning or "",
                    done=True,
                    response=response,
                )
            )
        else:
            on_chunk(StreamChunk(done=True, response=response))
    return response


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
