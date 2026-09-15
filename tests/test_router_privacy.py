import unittest
from unittest.mock import MagicMock

from ada.models.base import ModelProvider, ModelResponse
from ada.models.capabilities import ModelCapabilities
from ada.models.exceptions import ModelCapabilityError
from ada.models.openai_compatible import ProviderConnectionError
from ada.models.router import ModelRouter


def make_mock(
    name: str,
    check_ok: bool = True,
    complete_response: str = "OK",
    complete_error: Exception = None,
    caps: ModelCapabilities = None,
) -> MagicMock:
    m = MagicMock(spec=ModelProvider)
    m.model = name
    m.capabilities = caps or ModelCapabilities()
    if check_ok:
        m.check_connection.return_value = None
    else:
        m.check_connection.side_effect = ProviderConnectionError(f"{name} check_connection failed")
    if complete_error:
        m.complete.side_effect = complete_error
    else:
        m.complete.return_value = ModelResponse(text=complete_response, finish_reason="stop")
    return m


class TestModelRouterPrivacyAndCapabilities(unittest.TestCase):
    def test_local_mode_never_calls_cloud_on_failure(self):
        local_p = make_mock(
            "local-model",
            check_ok=False,
            complete_error=ProviderConnectionError("local crashed"),
        )
        cloud_p = make_mock("cloud-model", check_ok=True)

        router = ModelRouter(mode="local", local_provider=local_p, cloud_provider=cloud_p)
        with self.assertRaises(ProviderConnectionError):
            router.complete([{"role": "user", "content": "hello"}])

        cloud_p.check_connection.assert_not_called()
        cloud_p.complete.assert_not_called()

    def test_auto_mode_disallowed_cloud_fallback_fails_closed(self):
        local_p = make_mock(
            "local-model",
            check_ok=False,
            complete_error=ProviderConnectionError("local crashed"),
        )
        cloud_p = make_mock("cloud-model", check_ok=True)

        router = ModelRouter(
            mode="auto",
            local_provider=local_p,
            cloud_provider=cloud_p,
            allow_cloud_fallback=False,
        )
        with self.assertRaises(ProviderConnectionError) as ctx:
            router.complete([{"role": "user", "content": "hello"}])

        self.assertIn("disabled by privacy policy", str(ctx.exception))
        cloud_p.check_connection.assert_not_called()
        cloud_p.complete.assert_not_called()

    def test_auto_mode_allowed_cloud_fallback_succeeds(self):
        local_p = make_mock("local-model", check_ok=False)
        cloud_p = make_mock("cloud-model", check_ok=True, complete_response="cloud answer")

        router = ModelRouter(
            mode="auto",
            local_provider=local_p,
            cloud_provider=cloud_p,
            allow_cloud_fallback=True,
        )
        resp = router.complete([{"role": "user", "content": "hello"}])
        self.assertEqual(resp.text, "cloud answer")
        cloud_p.complete.assert_called_once()

    def test_required_capabilities_fail_closed_when_unknown(self):
        # capabilities.tool_calling is None (unknown)
        local_p = make_mock("local-model", check_ok=True, caps=ModelCapabilities(tool_calling=None))
        router = ModelRouter(mode="local", local_provider=local_p)

        with self.assertRaises(ModelCapabilityError):
            router.get_active_provider(required_capabilities=ModelCapabilities(tool_calling=True))

    def test_required_capabilities_succeeds_when_guaranteed(self):
        local_p = make_mock("local-model", check_ok=True, caps=ModelCapabilities(tool_calling=True))
        router = ModelRouter(mode="local", local_provider=local_p)

        prov = router.get_active_provider(required_capabilities=ModelCapabilities(tool_calling=True))
        self.assertIs(prov, local_p)


if __name__ == "__main__":
    unittest.main()
