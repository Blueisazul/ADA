from ada.models.base import ModelProvider
from ada.models.lmstudio import LMStudioProvider
from ada.models.ollama import OllamaProvider
from ada.models.openai_compatible import OpenAICompatibleProvider


def create_provider(provider: str, model: str, api_key: str | None = None, base_url: str | None = None, timeout: float = 60.0) -> ModelProvider:
    normalized = provider.lower().replace("_", "-")
    if normalized in {"ollama", "ollama-cloud", "ollama-local"}:
        if normalized == "ollama-cloud" and not base_url:
            base_url = "https://ollama.com/v1"
        elif normalized == "ollama-local" and not base_url:
            base_url = "http://localhost:11434/v1"
        return OllamaProvider(model, api_key, base_url, timeout)
    if normalized in {"lmstudio", "lm-studio"}:
        return LMStudioProvider(model, api_key, base_url, timeout)
    if normalized in {"openai", "openai-compatible", "openrouter", "gemini"}:
        return OpenAICompatibleProvider(model, api_key, base_url, timeout)
    raise ValueError(f"Unsupported ADA provider: {provider}")
