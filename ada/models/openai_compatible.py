from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI

from ada.models.base import ModelResponse, ToolCall


class ProviderConnectionError(RuntimeError):
    pass


class OpenAICompatibleProvider:
    def __init__(self, model: str, api_key: str | None, base_url: str | None = None, timeout: float = 60.0) -> None:
        self.model = model
        self.base_url = base_url
        self.api_key = api_key
        self.timeout = timeout
        self.client = OpenAI(api_key=api_key or "local", base_url=base_url, timeout=timeout)

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        kwargs: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            kwargs["tools"] = _format_tools_for_openai(tools)
            kwargs["tool_choice"] = "auto"
        response = self.client.chat.completions.create(**kwargs)
        message = response.choices[0].message
        calls = tuple(
            ToolCall(
                id=call.id,
                name=call.function.name,
                arguments=_parse_arguments(call.function.arguments),
            )
            for call in (message.tool_calls or [])
        )
        usage = None
        if response.usage:
            usage = {
                key: value
                for key, value in {
                    "input_tokens": response.usage.prompt_tokens,
                    "output_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                }.items()
                if value is not None
            }
        return ModelResponse(
            text=message.content or "",
            reasoning=getattr(message, "reasoning_content", None),
            tool_calls=calls,
            finish_reason=response.choices[0].finish_reason,
            usage=usage,
            raw=response,
        )

    def generate(self, prompt: str) -> str:
        res = self.complete(messages=[{"role": "user", "content": prompt}], tools=[])
        return res.text

    def check_connection(self) -> None:
        try:
            models = self.client.models.list()
            names = {item.id for item in models.data}
        except APITimeoutError as error:
            raise ProviderConnectionError("Model provider timed out while checking connection") from error
        except APIConnectionError as error:
            raise ProviderConnectionError(f"Could not connect to model provider at {self.base_url or 'the configured endpoint'}") from error
        except APIStatusError as error:
            raise ProviderConnectionError(f"Model provider returned HTTP {error.status_code}") from error
        if self.model not in names:
            raise ProviderConnectionError(f"Model '{self.model}' is not available from the configured provider")


def _parse_arguments(value: str) -> dict[str, Any]:
    import json

    parsed = json.loads(value or "{}")
    if not isinstance(parsed, dict):
        raise ValueError("Tool arguments must be a JSON object")
    return parsed


def _format_tools_for_openai(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    formatted: list[dict[str, Any]] = []
    for tool in tools:
        if isinstance(tool, dict) and "type" in tool and "function" in tool:
            formatted.append(tool)
        elif isinstance(tool, dict) and "name" in tool:
            formatted.append({
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("parameters", tool.get("argument_schema", tool.get("input_schema", {}))),
                },
            })
        else:
            formatted.append(tool)
    return formatted
