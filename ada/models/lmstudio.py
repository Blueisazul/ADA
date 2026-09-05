from ada.models.openai_compatible import OpenAICompatibleProvider


class LMStudioProvider(OpenAICompatibleProvider):
    def __init__(self, model: str, api_key: str | None = None, base_url: str | None = None, timeout: float = 60.0) -> None:
        super().__init__(model, api_key or "lm-studio", base_url or "http://localhost:1234/v1", timeout)
