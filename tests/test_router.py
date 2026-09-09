import unittest
from unittest.mock import MagicMock

from ada.models.base import ModelProvider, ModelResponse
from ada.models.openai_compatible import ProviderConnectionError
from ada.models.router import ModelRouter


def make_mock_provider(model_name: str, check_ok: bool = True, complete_response: str | None = "OK", complete_error: Exception | None = None) -> MagicMock:
    provider = MagicMock(spec=ModelProvider)
    provider.model = model_name

    if check_ok:
        provider.check_connection.return_value = None
    else:
        provider.check_connection.side_effect = ProviderConnectionError(f"Connection check failed for {model_name}")

    if complete_error:
        provider.complete.side_effect = complete_error
    elif complete_response is not None:
        provider.complete.return_value = ModelResponse(text=complete_response, finish_reason="stop")

    return provider


class ModelRouterUnitTests(unittest.TestCase):
    def test_router_explicit_local(self):
        local_p = make_mock_provider("qwen3:8b", check_ok=True, complete_response="Local text")
        cloud_p = make_mock_provider("gpt-oss:20b", check_ok=True, complete_response="Cloud text")

        router = ModelRouter(mode="local", local_provider=local_p, cloud_provider=cloud_p)
        self.assertEqual(router.model, "qwen3:8b")

        res = router.complete([{"role": "user", "content": "Hi"}], tools=[])
        self.assertEqual(res.text, "Local text")
        local_p.complete.assert_called_once()
        cloud_p.complete.assert_not_called()

    def test_router_explicit_cloud(self):
        local_p = make_mock_provider("qwen3:8b", check_ok=True, complete_response="Local text")
        cloud_p = make_mock_provider("gpt-oss:20b", check_ok=True, complete_response="Cloud text")

        router = ModelRouter(mode="cloud", local_provider=local_p, cloud_provider=cloud_p)
        self.assertEqual(router.model, "gpt-oss:20b")

        res = router.complete([{"role": "user", "content": "Hi"}], tools=[])
        self.assertEqual(res.text, "Cloud text")
        cloud_p.complete.assert_called_once()
        local_p.complete.assert_not_called()

    def test_router_auto_local_available(self):
        local_p = make_mock_provider("qwen3:8b", check_ok=True, complete_response="Local text")
        cloud_p = make_mock_provider("gpt-oss:20b", check_ok=True, complete_response="Cloud text")

        router = ModelRouter(mode="auto", local_provider=local_p, cloud_provider=cloud_p)
        self.assertEqual(router.model, "qwen3:8b")

        res = router.complete([{"role": "user", "content": "Hi"}], tools=[])
        self.assertEqual(res.text, "Local text")
        local_p.complete.assert_called_once()
        cloud_p.complete.assert_not_called()

    def test_router_auto_local_check_fails_cloud_available(self):
        local_p = make_mock_provider("qwen3:8b", check_ok=False)
        cloud_p = make_mock_provider("gpt-oss:20b", check_ok=True, complete_response="Cloud text")

        router = ModelRouter(mode="auto", local_provider=local_p, cloud_provider=cloud_p)
        self.assertEqual(router.model, "gpt-oss:20b")

        res = router.complete([{"role": "user", "content": "Hi"}], tools=[])
        self.assertEqual(res.text, "Cloud text")
        cloud_p.complete.assert_called_once()

    def test_router_error_when_both_fail(self):
        local_p = make_mock_provider("qwen3:8b", check_ok=False)
        cloud_p = make_mock_provider("gpt-oss:20b", check_ok=False)

        router = ModelRouter(mode="auto", local_provider=local_p, cloud_provider=cloud_p)
        with self.assertRaises(ProviderConnectionError):
            _ = router.model

        with self.assertRaises(ProviderConnectionError):
            router.complete([{"role": "user", "content": "Hi"}], tools=[])

    def test_router_auto_local_available_but_complete_fails_fallback_to_cloud(self):
        local_p = make_mock_provider(
            "qwen3:8b",
            check_ok=True,
            complete_error=ProviderConnectionError("Local dropped connection during complete"),
        )
        cloud_p = make_mock_provider("gpt-oss:20b", check_ok=True, complete_response="Cloud Fallback Text")

        router = ModelRouter(mode="auto", local_provider=local_p, cloud_provider=cloud_p)
        res = router.complete([{"role": "user", "content": "Hi"}], tools=[])

        self.assertEqual(res.text, "Cloud Fallback Text")
        local_p.complete.assert_called_once()
        cloud_p.complete.assert_called_once()

    def test_router_auto_local_responds_correctly_cloud_never_called(self):
        local_p = make_mock_provider("qwen3:8b", check_ok=True, complete_response="Local Success")
        cloud_p = make_mock_provider("gpt-oss:20b", check_ok=True, complete_response="Cloud Never Used")

        router = ModelRouter(mode="auto", local_provider=local_p, cloud_provider=cloud_p)
        res = router.complete([{"role": "user", "content": "Hi"}], tools=[])

        self.assertEqual(res.text, "Local Success")
        local_p.complete.assert_called_once()
        cloud_p.check_connection.assert_not_called()
        cloud_p.complete.assert_not_called()

    def test_router_explicit_local_never_calls_cloud(self):
        local_p = make_mock_provider("qwen3:8b", check_ok=True, complete_response="Strict Local")
        cloud_p = make_mock_provider("gpt-oss:20b", check_ok=True, complete_response="Cloud Should Not Touch")

        router = ModelRouter(mode="local", local_provider=local_p, cloud_provider=cloud_p)
        res = router.complete([{"role": "user", "content": "Hi"}], tools=[])

        self.assertEqual(res.text, "Strict Local")
        local_p.complete.assert_called_once()
        cloud_p.check_connection.assert_not_called()
        cloud_p.complete.assert_not_called()

    def test_router_explicit_cloud_never_calls_local(self):
        local_p = make_mock_provider("qwen3:8b", check_ok=True, complete_response="Local Should Not Touch")
        cloud_p = make_mock_provider("gpt-oss:20b", check_ok=True, complete_response="Strict Cloud")

        router = ModelRouter(mode="cloud", local_provider=local_p, cloud_provider=cloud_p)
        res = router.complete([{"role": "user", "content": "Hi"}], tools=[])

        self.assertEqual(res.text, "Strict Cloud")
        cloud_p.complete.assert_called_once()
        local_p.check_connection.assert_not_called()
        local_p.complete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
