import unittest
from unittest.mock import MagicMock, patch

from ada.models.base import ModelProvider, ModelResponse, ToolCall
from ada.models.ollama import OllamaProvider
from ada.models.openai_compatible import OpenAICompatibleProvider
from ada.models.registry import create_provider


class ModelProviderUnitTests(unittest.TestCase):
    def test_ollama_provider_default_local_config(self):
        provider = OllamaProvider("qwen3:8b")
        self.assertEqual(provider.model, "qwen3:8b")
        self.assertEqual(provider.base_url, "http://localhost:11434/v1")
        self.assertEqual(provider.api_key, "ollama")
        self.assertEqual(provider.timeout, 60.0)

    def test_ollama_provider_custom_config(self):
        provider = OllamaProvider(
            model="qwen3:8b",
            api_key="cloud-secret-token",
            base_url="https://ollama.cloud.example.com/v1",
            timeout=45.0,
        )
        self.assertEqual(provider.model, "qwen3:8b")
        self.assertEqual(provider.base_url, "https://ollama.cloud.example.com/v1")
        self.assertEqual(provider.api_key, "cloud-secret-token")
        self.assertEqual(provider.timeout, 45.0)

    def test_create_provider_registry_ollama(self):
        provider = create_provider(
            provider="ollama",
            model="qwen3:8b",
            api_key="my-key",
            base_url="http://custom-host:11434/v1",
            timeout=30.0,
        )
        self.assertIsInstance(provider, OllamaProvider)
        self.assertTrue(isinstance(provider, ModelProvider))
        self.assertEqual(provider.model, "qwen3:8b")
        self.assertEqual(provider.base_url, "http://custom-host:11434/v1")
        self.assertEqual(provider.api_key, "my-key")
    def test_create_provider_registry_ollama_cloud_and_local(self):
        provider_cloud = create_provider("ollama-cloud", "gpt-oss:20b", api_key="secret-key")
        self.assertIsInstance(provider_cloud, OllamaProvider)
        self.assertEqual(provider_cloud.base_url, "https://ollama.com/v1")
        self.assertEqual(provider_cloud.api_key, "secret-key")

        provider_local = create_provider("ollama-local", "qwen3:8b")
        self.assertIsInstance(provider_local, OllamaProvider)
        self.assertEqual(provider_local.base_url, "http://localhost:11434/v1")
        self.assertEqual(provider_local.api_key, "ollama")

    def test_model_provider_protocol_compliance(self):
        provider = OllamaProvider("qwen3:8b")
        self.assertTrue(hasattr(provider, "complete"))
        self.assertTrue(hasattr(provider, "check_connection"))
        self.assertTrue(callable(getattr(provider, "complete")))
        self.assertTrue(callable(getattr(provider, "check_connection")))

    @patch("ada.models.openai_compatible.OpenAI")
    def test_ollama_provider_complete_mocked(self, mock_openai_cls):
        mock_client = MagicMock()
        mock_openai_cls.return_value = mock_client
        mock_choice = MagicMock()
        mock_choice.message.content = "Mocked LLM answer"
        mock_choice.message.reasoning_content = None
        mock_choice.message.tool_calls = None
        mock_choice.finish_reason = "stop"

        mock_response = MagicMock()
        mock_response.choices = [mock_choice]
        mock_response.usage = None
        mock_client.chat.completions.create.return_value = mock_response

        provider = OllamaProvider("qwen3:8b")
        messages = [{"role": "user", "content": "Hello"}]
        result = provider.complete(messages, tools=[])

        self.assertIsInstance(result, ModelResponse)
        self.assertEqual(result.text, "Mocked LLM answer")
        self.assertEqual(result.finish_reason, "stop")
        mock_client.chat.completions.create.assert_called_once_with(
            model="qwen3:8b",
            messages=messages,
        )

    @patch("ada.models.openai_compatible.OpenAI")
    def test_ollama_provider_check_connection_mocked(self, mock_openai_cls):
        mock_client = MagicMock()
        mock_openai_cls.return_value = mock_client
        mock_model_item = MagicMock()
        mock_model_item.id = "qwen3:8b"
        mock_client.models.list.return_value.data = [mock_model_item]

        provider = OllamaProvider("qwen3:8b")
        provider.check_connection()  # should not raise
        mock_client.models.list.assert_called_once()


    @patch("ada.models.openai_compatible.OpenAI")
    def test_tool_formatting_flat_and_openai_specs(self, mock_openai_cls):
        from ada.models.openai_compatible import _format_tools_for_openai

        # A. Flat tool
        flat_tool = {
            "name": "list_files",
            "description": "Lista archivos",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        }
        formatted_flat = _format_tools_for_openai([flat_tool])
        self.assertEqual(len(formatted_flat), 1)
        self.assertEqual(formatted_flat[0]["type"], "function")
        self.assertEqual(formatted_flat[0]["function"]["name"], "list_files")
        self.assertEqual(formatted_flat[0]["function"]["description"], "Lista archivos")
        self.assertEqual(formatted_flat[0]["function"]["parameters"]["required"], ["path"])

        # B & C. OpenAI-formatted tool remains intact
        openai_tool = {
            "type": "function",
            "function": {
                "name": "read_files",
                "description": "Lee archivos",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        }
        formatted_openai = _format_tools_for_openai([openai_tool])
        self.assertEqual(formatted_openai, [openai_tool])

    @patch("ada.models.openai_compatible.OpenAI")
    def test_complete_sends_formatted_tools_and_receives_valid_tool_call(self, mock_openai_cls):
        mock_client = MagicMock()
        mock_openai_cls.return_value = mock_client

        mock_tool_call = MagicMock()
        mock_tool_call.id = "call_12345"
        mock_tool_call.function.name = "list_files"
        mock_tool_call.function.arguments = '{"path": "."}'

        mock_choice = MagicMock()
        mock_choice.message.content = ""
        mock_choice.message.reasoning_content = None
        mock_choice.message.tool_calls = [mock_tool_call]
        mock_choice.finish_reason = "tool_calls"

        mock_response = MagicMock()
        mock_response.choices = [mock_choice]
        mock_response.usage = None
        mock_client.chat.completions.create.return_value = mock_response

        provider = OllamaProvider("qwen3:8b")
        flat_tools = [
            {
                "name": "list_files",
                "description": "Lista archivos",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            }
        ]
        result = provider.complete([{"role": "user", "content": "list files"}], tools=flat_tools)

        # D. complete() sent formatted tools to client
        mock_client.chat.completions.create.assert_called_once_with(
            model="qwen3:8b",
            messages=[{"role": "user", "content": "list files"}],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "list_files",
                        "description": "Lista archivos",
                        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
                    },
                }
            ],
            tool_choice="auto",
        )

        # E. Produces ToolCall with name="list_files"
        self.assertEqual(len(result.tool_calls), 1)
        self.assertEqual(result.tool_calls[0].name, "list_files")
        self.assertEqual(result.tool_calls[0].arguments, {"path": "."})


if __name__ == "__main__":
    unittest.main()

