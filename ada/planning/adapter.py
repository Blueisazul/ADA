from typing import Any, Optional
from ada.core.llm_client import LLMClient


class ProviderLLMClientAdapter(LLMClient):
    """
    Adapts a modern ModelProvider / ModelRouter to the legacy LLMClient interface
    expected by QwenPlanner.
    """

    def __init__(self, provider: Any) -> None:
        self.provider = provider

    def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        response = self.provider.complete(messages, tools=[])
        return response.text or ""
