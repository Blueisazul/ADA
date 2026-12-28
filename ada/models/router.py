from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional

from ada.models.base import ModelProvider, ModelResponse, StreamChunk, get_model_capabilities, stream_completion
from ada.models.capabilities import ModelCapabilities
from ada.models.exceptions import ModelCapabilityError, ModelUnavailableError
from ada.models.openai_compatible import ProviderConnectionError


class ModelRouter:
    """
    ModelRouter routes LLM requests between Local, Cloud, or Auto fallback mode.
    Implements the ModelProvider protocol.
    Enforces privacy policy:
      - mode='local': Never calls cloud provider under any circumstance.
      - mode='cloud': Calls cloud provider only.
      - mode='auto': Tries local first; falls back to cloud ONLY if allow_cloud_fallback is True.
    """

    def __init__(
        self,
        mode: str = "auto",
        local_provider: Optional[ModelProvider] = None,
        cloud_provider: Optional[ModelProvider] = None,
        allow_cloud_fallback: bool = True,
    ) -> None:
        self.mode = (mode or "auto").lower().strip()
        if self.mode not in {"local", "cloud", "auto"}:
            raise ValueError(f"Invalid router mode: '{mode}'. Must be 'local', 'cloud', or 'auto'.")
        self.local_provider = local_provider
        self.cloud_provider = cloud_provider
        self.allow_cloud_fallback = allow_cloud_fallback

    @property
    def model(self) -> str:
        provider = self.get_active_provider()
        return provider.model if provider else "router"

    @property
    def capabilities(self) -> ModelCapabilities:
        try:
            provider = self.get_active_provider()
            return get_model_capabilities(provider)
        except Exception:
            return ModelCapabilities()

    def get_active_provider(
        self,
        required_capabilities: Optional[ModelCapabilities] = None,
    ) -> ModelProvider:
        """
        Resolves the active provider respecting routing mode, health, and optional capability requirements.
        """
        if self.mode == "local":
            if not self.local_provider:
                raise ProviderConnectionError("Local model provider is not configured.")
            self._verify_required_capabilities(self.local_provider, required_capabilities)
            return self.local_provider

        if self.mode == "cloud":
            if not self.cloud_provider:
                raise ProviderConnectionError("Cloud model provider is not configured.")
            self._verify_required_capabilities(self.cloud_provider, required_capabilities)
            return self.cloud_provider

        # Auto mode: try Local first
        if self.local_provider:
            try:
                self.local_provider.check_connection()
                self._verify_required_capabilities(self.local_provider, required_capabilities)
                return self.local_provider
            except Exception:
                pass

        # If local failed or unavailable, check if cloud fallback is permitted
        if not self.allow_cloud_fallback:
            raise ProviderConnectionError(
                "Local model provider is unavailable and cloud fallback is disabled by privacy policy."
            )

        if self.cloud_provider:
            try:
                self.cloud_provider.check_connection()
                self._verify_required_capabilities(self.cloud_provider, required_capabilities)
                return self.cloud_provider
            except Exception as err:
                raise ProviderConnectionError(
                    f"No model provider available. Local check failed and Cloud check failed: {err}"
                ) from err

        raise ProviderConnectionError("No model provider configured for Auto mode.")

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> ModelResponse:
        req_caps = ModelCapabilities(tool_calling=True) if tools else None

        if self.mode == "local":
            if not self.local_provider:
                raise ProviderConnectionError("Local model provider is not configured.")
            return self._call_provider(self.local_provider, messages, tools, response_format)

        if self.mode == "cloud":
            if not self.cloud_provider:
                raise ProviderConnectionError("Cloud model provider is not configured.")
            return self._call_provider(self.cloud_provider, messages, tools, response_format)

        # Auto mode
        if self.local_provider:
            try:
                self.local_provider.check_connection()
                return self._call_provider(self.local_provider, messages, tools, response_format)
            except Exception:
                pass

        if not self.allow_cloud_fallback:
            raise ProviderConnectionError(
                "Local model completion failed and cloud fallback is disabled by privacy policy."
            )

        if self.cloud_provider:
            try:
                self.cloud_provider.check_connection()
                return self._call_provider(self.cloud_provider, messages, tools, response_format)
            except Exception as err:
                raise ProviderConnectionError(f"Cloud model provider completion failed: {err}") from err

        raise ProviderConnectionError("No model provider available for completion in Auto mode.")

    def _call_provider(
        self,
        provider: ModelProvider,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]],
        response_format: Optional[dict[str, Any]],
    ) -> ModelResponse:
        try:
            return provider.complete(messages, tools=tools, response_format=response_format)
        except TypeError:
            # Backward compatibility with providers that only accept (messages, tools)
            return provider.complete(messages, tools=tools or [])

    def complete_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> Iterator[StreamChunk]:
        """
        Streaming completion respecting ModelRouter privacy policy (local / cloud / auto).
        Falls back to single-chunk synchronous complete() if the active provider does not
        implement complete_stream().
        """
        provider = self.get_active_provider()
        stream_fn = getattr(provider, "complete_stream", None)
        if callable(stream_fn):
            try:
                yield from stream_fn(messages, tools=tools, response_format=response_format)
            except TypeError:
                yield from stream_fn(messages, tools=tools)
            return

        response = self._call_provider(provider, messages, tools, response_format)
        yield StreamChunk(
            text_delta=response.text or "",
            reasoning_delta=response.reasoning or "",
            done=True,
            response=response,
        )

    def check_connection(self) -> None:
        if self.mode == "local":
            if not self.local_provider:
                raise ProviderConnectionError("Local model provider is not configured.")
            self.local_provider.check_connection()
            return

        if self.mode == "cloud":
            if not self.cloud_provider:
                raise ProviderConnectionError("Cloud model provider is not configured.")
            self.cloud_provider.check_connection()
            return

        # Auto mode
        if self.local_provider:
            try:
                self.local_provider.check_connection()
                return
            except Exception:
                pass

        if not self.allow_cloud_fallback:
            raise ProviderConnectionError(
                "Local model provider unavailable and cloud fallback is disabled by privacy policy."
            )

        if self.cloud_provider:
            self.cloud_provider.check_connection()
            return

        raise ProviderConnectionError("No model provider available in Auto mode.")

    def _verify_required_capabilities(
        self,
        provider: ModelProvider,
        required: Optional[ModelCapabilities],
    ) -> None:
        if not required:
            return
        caps = get_model_capabilities(provider)
        if required.tool_calling is True and not caps.supports_tools_guaranteed():
            raise ModelCapabilityError(
                f"Provider for '{provider.model}' does not guarantee required tool_calling capability."
            )
        if required.context_window is not None:
            if caps.context_window is not None and caps.context_window < required.context_window:
                raise ModelCapabilityError(
                    f"Provider context window ({caps.context_window}) is smaller than required ({required.context_window})."
                )
