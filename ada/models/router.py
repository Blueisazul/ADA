from typing import Any
from ada.models.base import ModelProvider, ModelResponse
from ada.models.openai_compatible import ProviderConnectionError


class ModelRouter:
    """
    ModelRouter routes LLM requests between Local, Cloud, or Auto fallback mode.
    Implements the ModelProvider protocol.
    """

    def __init__(
        self,
        mode: str = "auto",
        local_provider: ModelProvider | None = None,
        cloud_provider: ModelProvider | None = None,
    ) -> None:
        self.mode = (mode or "auto").lower().strip()
        if self.mode not in {"local", "cloud", "auto"}:
            raise ValueError(f"Invalid router mode: '{mode}'. Must be 'local', 'cloud', or 'auto'.")
        self.local_provider = local_provider
        self.cloud_provider = cloud_provider

    @property
    def model(self) -> str:
        provider = self.get_active_provider()
        return provider.model if provider else "router"

    def get_active_provider(self) -> ModelProvider:
        if self.mode == "local":
            if not self.local_provider:
                raise ProviderConnectionError("Local model provider is not configured.")
            return self.local_provider

        if self.mode == "cloud":
            if not self.cloud_provider:
                raise ProviderConnectionError("Cloud model provider is not configured.")
            return self.cloud_provider

        # Auto mode: try Local first
        if self.local_provider:
            try:
                self.local_provider.check_connection()
                return self.local_provider
            except Exception:
                pass

        if self.cloud_provider:
            try:
                self.cloud_provider.check_connection()
                return self.cloud_provider
            except Exception as err:
                raise ProviderConnectionError(
                    f"No model provider available. Local check failed and Cloud check failed: {err}"
                ) from err

        raise ProviderConnectionError("No model provider configured for Auto mode.")

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        if self.mode == "local":
            if not self.local_provider:
                raise ProviderConnectionError("Local model provider is not configured.")
            return self.local_provider.complete(messages, tools)

        if self.mode == "cloud":
            if not self.cloud_provider:
                raise ProviderConnectionError("Cloud model provider is not configured.")
            return self.cloud_provider.complete(messages, tools)

        # Auto mode
        if self.local_provider:
            try:
                self.local_provider.check_connection()
                return self.local_provider.complete(messages, tools)
            except Exception as err:
                # Local provider connection or execution error -> Fallback to Cloud
                pass

        if self.cloud_provider:
            try:
                self.cloud_provider.check_connection()
                return self.cloud_provider.complete(messages, tools)
            except Exception as err:
                raise ProviderConnectionError(f"Cloud model provider completion failed: {err}") from err

        raise ProviderConnectionError("No model provider available for completion in Auto mode.")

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

        if self.cloud_provider:
            self.cloud_provider.check_connection()
            return

        raise ProviderConnectionError("No model provider available in Auto mode.")
