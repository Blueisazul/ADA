from __future__ import annotations

from typing import Optional

from ada.models.base import ModelProvider
from ada.models.capabilities import ModelCapabilities
from ada.models.lmstudio import LMStudioProvider
from ada.models.ollama import OllamaProvider
from ada.models.openai_compatible import OpenAICompatibleProvider


def create_provider(
    provider: str,
    model: str,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    timeout: float = 60.0,
    capabilities: Optional[ModelCapabilities] = None,
) -> ModelProvider:
    normalized = provider.lower().replace("_", "-")
    if normalized in {"ollama", "ollama-cloud", "ollama-local"}:
        if normalized == "ollama-cloud" and not base_url:
            base_url = "https://ollama.com/v1"
        elif normalized == "ollama-local" and not base_url:
            base_url = "http://localhost:11434/v1"
        return OllamaProvider(model, api_key, base_url, timeout, capabilities=capabilities)
    if normalized in {"lmstudio", "lm-studio"}:
        return LMStudioProvider(model, api_key, base_url, timeout, capabilities=capabilities)
    if normalized in {"openai", "openai-compatible", "openrouter", "gemini"}:
        return OpenAICompatibleProvider(model, api_key, base_url, timeout, capabilities=capabilities)
    if normalized in {"test-mock", "mock"}:
        import os
        from ada.models.base import ModelResponse, ToolCall

        class TestMockProvider:
            def __init__(self, model_name: str, caps: Optional[ModelCapabilities] = None) -> None:
                self.model = model_name
                self.capabilities = caps or ModelCapabilities(tool_calling=True, structured_output=True)

            def complete(
                self,
                messages: list[dict],
                tools: list[dict] = None,
                response_format: dict = None,
            ) -> ModelResponse:
                last_msg = messages[-1] if messages else {}
                if last_msg.get("role") == "tool":
                    content = str(last_msg.get("content", ""))
                    if "PermissionError" in content or "denied" in content or "rejected" in content or "expired" in content:
                        raise PermissionError(f"Operation denied by policy: {content}")
                    return ModelResponse(
                        text=f"Processed tool result: {content}",
                        finish_reason="stop",
                    )
                tool_to_call = os.getenv("ADA_TEST_MOCK_TOOL", "apply_patch")

                if tool_to_call == "apply_patch":
                    target_path = os.getenv("ADA_TEST_MOCK_FILE", "sample.txt")
                    return ModelResponse(
                        text="Applying requested patch",
                        tool_calls=(
                            ToolCall(id="tc_mock_1", name="apply_patch", arguments={"path": target_path, "content": "mutated content"}),
                        ),
                    )
                return ModelResponse(text="Direct response without tools", finish_reason="stop")

            def check_connection(self) -> None:
                pass

        return TestMockProvider(model, capabilities)
    raise ValueError(f"Unsupported ADA provider: {provider}")
