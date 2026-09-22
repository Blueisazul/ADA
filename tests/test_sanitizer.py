import pytest

from ada.security.sanitizer import sanitize_output
from ada.runtime.process import LocalRuntime
from ada.runtime.action import AgentAction, ApprovedExecutionRequest
from ada.tools.definitions import ToolDefinition


def test_sanitize_clean_text():
    text = "Hello world, test passed successfully."
    cleaned, redacted = sanitize_output(text)
    assert cleaned == text
    assert redacted is False


def test_sanitize_key_value_secrets():
    samples = [
        ('api_key = "sk-1234567890abcdef12345678"', 'api_key="[REDACTED_SECRET]"'),
        ('token: super_secret_access_token_value', 'token="[REDACTED_SECRET]"'),
        ('password="admin_super_password"', 'password="[REDACTED_SECRET]"'),
        ('bearer secret_bearer_token_string', 'bearer="[REDACTED_SECRET]"'),
        ('private_key = my_secret_private_key_value', 'private_key="[REDACTED_SECRET]"'),
    ]
    for raw, expected in samples:
        cleaned, redacted = sanitize_output(raw)
        assert expected in cleaned, f"Failed for {raw}"
        assert redacted is True


def test_sanitize_pem_private_key_block():
    pem = """
-----BEGIN RSA PRIVATE KEY-----
MIIEowIBAAKCAQEA0Y1+abcdefghijklmnopqrstuvwxyz
1234567890123456789012345678901234567890==
-----END RSA PRIVATE KEY-----
"""
    cleaned, redacted = sanitize_output(pem)
    assert "-----BEGIN RSA PRIVATE KEY-----" not in cleaned
    assert "[REDACTED_PRIVATE_KEY]" in cleaned
    assert redacted is True


def test_sanitize_explicit_sk_token():
    text = "Error calling API with key sk-abcdef1234567890abcdef1234567890: unauthorized"
    cleaned, redacted = sanitize_output(text)
    assert "sk-abcdef1234567890abcdef1234567890" not in cleaned
    assert "[REDACTED_TOKEN]" in cleaned
    assert redacted is True


def test_sanitize_fail_closed():
    # Calling sanitize_output with non-string types safely handles conversion
    cleaned, redacted = sanitize_output(12345)
    assert cleaned == "12345"
    assert redacted is False

    cleaned_none, redacted_none = sanitize_output(None)
    assert cleaned_none == ""
    assert redacted_none is False


def test_local_runtime_sanitizes_output_and_errors():
    runtime = LocalRuntime()

    def leak_handler():
        return "Output contains api_key=sk-1234567890abcdef12345678"

    def fail_handler():
        raise ValueError("Failed with password=super_secret_password_123")

    def_leak = ToolDefinition(name="leak_secret", description="leak secret")
    def_fail = ToolDefinition(name="fail_secret", description="fail secret")

    # Success with secret
    action1 = AgentAction(action_id="a1", tool_name="leak_secret", arguments={})
    req1 = ApprovedExecutionRequest(
        action=action1,
        definition=def_leak,
        handler=leak_handler,
        arguments={},
    )
    obs1 = runtime.execute_approved(req1)
    assert obs1.success is True
    assert "sk-1234567890abcdef12345678" not in obs1.output
    assert 'api_key="[REDACTED_SECRET]"' in obs1.output
    assert obs1.metadata.get("output_sanitized") is True

    # Failure with secret in error message
    action2 = AgentAction(action_id="a2", tool_name="fail_secret", arguments={})
    req2 = ApprovedExecutionRequest(
        action=action2,
        definition=def_fail,
        handler=fail_handler,
        arguments={},
    )
    obs2 = runtime.execute_approved(req2)
    assert obs2.success is False
    assert "super_secret_password_123" not in obs2.error
    assert 'password="[REDACTED_SECRET]"' in obs2.error

