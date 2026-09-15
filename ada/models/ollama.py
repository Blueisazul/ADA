from __future__ import annotations

from typing import Optional

from ada.models.capabilities import ModelCapabilities
from ada.models.openai_compatible import OpenAICompatibleProvider


class OllamaProvider(OpenAICompatibleProvider):
    """
    Ollama adapter over its OpenAI-compatible /v1 endpoint.
    Reports tri-state capabilities without assuming tools or context window unless specified.
    """

    def __init__(
        self,
        model: str,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: float = 60.0,
        capabilities: Optional[ModelCapabilities] = None,
    ) -> None:
        super().__init__(
            model=model,
            api_key=api_key or "ollama",
            base_url=base_url or "http://localhost:11434/v1",
            timeout=timeout,
            capabilities=capabilities,
        )
