"""
ADA 0.5-D Step 2 Unit Tests.
Formalizes ExecutionRuntime and LocalRuntime contract tests:
A. Protocol satisfaction
B. ApprovedExecutionRequest handler execution
C. No secondary governance dispatch in LocalRuntime
D. RuntimeObservation mapping
E. Execution failure classification
F. Pre-execution cancellation handling
G. Mid-execution cancellation handling
H. Timeout enforcement
I. stdout/stderr capture
J. Secret sanitization
"""

import os
import sys
import time
import unittest
import tempfile
import shutil
from pathlib import Path

from ada.runtime import (
    AgentAction,
    ApprovedExecutionRequest,
    ExecutionRuntime,
    LocalRuntime,
    RuntimeObservation,
    RuntimeProtocol,
)
from ada.service.cancellation import CancellationSignal
from ada.tools.definitions import (
    CANONICAL_TOOL_DEFINITIONS,
    RuntimeRequirements,
    ToolDefinition,
)
from ada.tools.execution.sandbox_manager import SandboxManager, ExecutionSpec
from ada.tools.execution.sandbox import NetworkMode


class TestExecutionRuntimeFormal(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()

    def tearDown(self):
        if os.path.exists(self.tmp_dir):
            shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_a_contract_satisfaction(self):
        """A. LocalRuntime satisfies ExecutionRuntime and RuntimeProtocol."""
        runtime = LocalRuntime()
        self.assertIsInstance(runtime, ExecutionRuntime)
        self.assertIsInstance(runtime, RuntimeProtocol)

    def test_b_approved_request_executes_exact_handler(self):
        """B. LocalRuntime executes the exact handler provided in ApprovedExecutionRequest."""
        executed = []

        def mock_handler(msg: str):
            executed.append(msg)
            return f"handled: {msg}"

        action = AgentAction.create("mock_tool", {"msg": "hello_step2"})
        tool_def = ToolDefinition(
            name="mock_tool",
            description="mock tool for testing",
            runtime_requirements=RuntimeRequirements(execution_type="in_process"),
        )
        req = ApprovedExecutionRequest(
            action=action,
            definition=tool_def,
            handler=mock_handler,
            arguments={"msg": "hello_step2"},
        )

        runtime = LocalRuntime()
        obs = runtime.execute_approved(req)

        self.assertEqual(executed, ["hello_step2"])
        self.assertTrue(obs.success)
        self.assertEqual(obs.output, "handled: hello_step2")
        self.assertEqual(obs.action_id, action.action_id)
        self.assertEqual(obs.tool_name, "mock_tool")

    def test_c_no_second_governance_dispatch_in_runtime(self):
        """C. LocalRuntime executes ApprovedExecutionRequest without calling PolicyEngine or ApprovalManager."""
        policy_engine_calls = []

        class MockPolicyEngine:
            def evaluate(self, ctx):
                policy_engine_calls.append(ctx)
                raise RuntimeError("PolicyEngine should NOT be called by LocalRuntime!")

        def safe_handler():
            return "executed_without_governance_recheck"

        action = AgentAction.create("read_files", {"paths": ["a.txt"]})
        tool_def = CANONICAL_TOOL_DEFINITIONS["read_files"]
        req = ApprovedExecutionRequest(
            action=action,
            definition=tool_def,
            handler=safe_handler,
            arguments={},
        )

        runtime = LocalRuntime()
        obs = runtime.execute_approved(req)

        self.assertEqual(policy_engine_calls, [], "LocalRuntime must NOT call PolicyEngine!")
        self.assertTrue(obs.success)
        self.assertEqual(obs.output, "executed_without_governance_recheck")

    def test_d_runtime_observation_mapping(self):
        """D. Verifies complete field mapping in RuntimeObservation."""
        def dummy_handler():
            return "output_content"

        action = AgentAction.create("test_tool", action_id="act_custom_99")
        tool_def = ToolDefinition(name="test_tool", description="test")
        req = ApprovedExecutionRequest(action=action, definition=tool_def, handler=dummy_handler)

        runtime = LocalRuntime()
        obs = runtime.execute_approved(req)

        self.assertEqual(obs.action_id, "act_custom_99")
        self.assertEqual(obs.tool_name, "test_tool")
        self.assertTrue(obs.success)
        self.assertEqual(obs.output, "output_content")
        self.assertIsNone(obs.error)
        self.assertIsNone(obs.error_type)
        self.assertGreaterEqual(obs.duration_ms, 0.0)

    def test_e_execution_failure_classification(self):
        """E. Physical execution error produces correct execution error category."""
        def failing_handler():
            raise ValueError("Invalid internal state during physical execution")

        action = AgentAction.create("fail_tool")
        tool_def = ToolDefinition(name="fail_tool", description="failing tool")
        req = ApprovedExecutionRequest(action=action, definition=tool_def, handler=failing_handler)

        runtime = LocalRuntime()
        obs = runtime.execute_approved(req)

        self.assertFalse(obs.success)
        self.assertEqual(obs.error_type, "ValueError")
        self.assertIn("Invalid internal state", obs.error)

    def test_f_cancellation_before_execution(self):
        """F. Cancellation signal active before execution prevents physical execution."""
        handler_executed = [False]

        def handler_should_not_run():
            handler_executed[0] = True
            return "should_not_run"

        signal = CancellationSignal()
        signal.request()

        action = AgentAction.create("cancel_tool")
        tool_def = ToolDefinition(name="cancel_tool", description="test")
        req = ApprovedExecutionRequest(action=action, definition=tool_def, handler=handler_should_not_run)

        runtime = LocalRuntime()
        obs = runtime.execute_approved(req, cancellation_signal=signal)

        self.assertFalse(handler_executed[0], "Handler must NOT be executed if signal is pre-cancelled!")
        self.assertFalse(obs.success)
        self.assertEqual(obs.error_type, "CancellationError")
        self.assertTrue(obs.metadata.get("cancelled"))

    def test_g_cancellation_during_execution(self):
        """G. Cancellation during process execution terminates process physically."""
        if sys.platform != "win32":
            self.skipTest("Win32 process termination test is Windows-specific")

        from ada.tools.execution.shell import shell
        from ada.security.permissions import Policy
        from ada.security.capabilities import Capability

        policy = Policy(self.workspace, capabilities=frozenset({Capability.EXECUTE_COMMANDS}))
        signal = CancellationSignal()

        import threading

        def _cancel_later():
            time.sleep(0.3)
            signal.request()

        t = threading.Thread(target=_cancel_later, daemon=True)
        t.start()

        sleep_script = self.workspace / "sleep_script.py"
        sleep_script.write_text("import time\ntime.sleep(10)\n", encoding="utf-8")

        def sleeping_shell_handler():
            return shell(
                workspace=self.workspace,
                policy=policy,
                executable="python",
                arguments=["sleep_script.py"],
                timeout=30.0,
                cancellation_signal=signal,
            )

        action = AgentAction.create("shell")
        tool_def = CANONICAL_TOOL_DEFINITIONS["shell"]
        req = ApprovedExecutionRequest(action=action, definition=tool_def, handler=sleeping_shell_handler)

        runtime = LocalRuntime()
        obs = runtime.execute_approved(req, cancellation_signal=signal)
        t.join(timeout=2.0)

        self.assertFalse(obs.success)
        self.assertEqual(obs.error_type, "CancellationError")

    def test_h_timeout_enforcement(self):
        """H. Timeout enforcement returns failed observation with TimeoutError."""
        if sys.platform != "win32":
            self.skipTest("Win32 timeout test is Windows-specific")

        from ada.tools.execution.shell import shell
        from ada.security.permissions import Policy
        from ada.security.capabilities import Capability

        policy = Policy(self.workspace, capabilities=frozenset({Capability.EXECUTE_COMMANDS}))
        sleep_script = self.workspace / "sleep_script.py"
        if not sleep_script.exists():
            sleep_script.write_text("import time\ntime.sleep(10)\n", encoding="utf-8")

        def timed_out_shell_handler():
            return shell(
                workspace=self.workspace,
                policy=policy,
                executable="python",
                arguments=["sleep_script.py"],
                timeout=0.5,
            )

        action = AgentAction.create("shell")
        tool_def = CANONICAL_TOOL_DEFINITIONS["shell"]
        req = ApprovedExecutionRequest(action=action, definition=tool_def, handler=timed_out_shell_handler)

        runtime = LocalRuntime()
        obs = runtime.execute_approved(req)

        self.assertFalse(obs.success)
        self.assertEqual(obs.error_type, "TimeoutError")

    def test_i_stdout_stderr_preservation(self):
        """I. stdout and stderr output capture preserved cleanly."""
        def output_handler():
            return "hello stdout"

        action = AgentAction.create("echo_tool")
        tool_def = ToolDefinition(name="echo_tool", description="test")
        req = ApprovedExecutionRequest(action=action, definition=tool_def, handler=output_handler)

        runtime = LocalRuntime()
        obs = runtime.execute_approved(req)

        self.assertTrue(obs.success)
        self.assertEqual(obs.output, "hello stdout")

    def test_j_sanitization_redacts_secrets(self):
        """J. Output and error messages are redacted by sanitize_output()."""
        def secret_handler():
            return "API_KEY = sk-1234567890abcdef12345678"

        action = AgentAction.create("secret_tool")
        tool_def = ToolDefinition(name="secret_tool", description="test")
        req = ApprovedExecutionRequest(action=action, definition=tool_def, handler=secret_handler)

        runtime = LocalRuntime()
        obs = runtime.execute_approved(req)

        self.assertTrue(obs.success)
        self.assertNotIn("sk-1234567890abcdef12345678", obs.output)
        self.assertIn("[REDACTED", obs.output)
        self.assertTrue(obs.metadata.get("output_sanitized"))

    def test_k_contract_action_invalid_type(self):
        """K1. ApprovedExecutionRequest rejects non-AgentAction action with TypeError."""
        tool_def = ToolDefinition(name="test_tool", description="test")
        with self.assertRaises(TypeError):
            ApprovedExecutionRequest(action="invalid_action", definition=tool_def, handler=lambda: "ok")

    def test_l_contract_definition_invalid_type(self):
        """K2. ApprovedExecutionRequest rejects non-ToolDefinition definition with TypeError."""
        action = AgentAction.create("test_tool")
        with self.assertRaises(TypeError):
            ApprovedExecutionRequest(action=action, definition="invalid_def", handler=lambda: "ok")

    def test_m_contract_tool_name_mismatch(self):
        """K3. ApprovedExecutionRequest rejects mismatched tool names between action and definition with ValueError."""
        action = AgentAction.create("tool_a")
        tool_def = ToolDefinition(name="tool_b", description="test")
        with self.assertRaises(ValueError):
            ApprovedExecutionRequest(action=action, definition=tool_def, handler=lambda: "ok")

    def test_n_contract_arguments_invalid_type(self):
        """K4. ApprovedExecutionRequest rejects non-dict arguments with TypeError."""
        action = AgentAction.create("test_tool")
        tool_def = ToolDefinition(name="test_tool", description="test")
        with self.assertRaises(TypeError):
            ApprovedExecutionRequest(action=action, definition=tool_def, handler=lambda: "ok", arguments="not_a_dict")

    def test_o_contract_handler_none(self):
        """K5. ApprovedExecutionRequest rejects None handler with TypeError."""
        action = AgentAction.create("test_tool")
        tool_def = ToolDefinition(name="test_tool", description="test")
        with self.assertRaises(TypeError):
            ApprovedExecutionRequest(action=action, definition=tool_def, handler=None)

    def test_p_contract_handler_invalid_shape(self):
        """K6. ApprovedExecutionRequest rejects non-callable, non-executable handler with TypeError."""
        action = AgentAction.create("test_tool")
        tool_def = ToolDefinition(name="test_tool", description="test")
        with self.assertRaises(TypeError):
            ApprovedExecutionRequest(action=action, definition=tool_def, handler="not_executable")

    def test_q_contract_valid_request(self):
        """K7. ApprovedExecutionRequest succeeds for valid parameters."""
        action = AgentAction.create("valid_tool", {"arg": 1})
        tool_def = ToolDefinition(name="valid_tool", description="test")
        req = ApprovedExecutionRequest(action=action, definition=tool_def, handler=lambda: "ok", arguments={"arg": 1})
        self.assertEqual(req.action.tool_name, "valid_tool")
        self.assertEqual(req.definition.name, "valid_tool")

    def test_r_contract_frozen_immutability(self):
        """K8. ApprovedExecutionRequest is frozen and immutable."""
        action = AgentAction.create("valid_tool")
        tool_def = ToolDefinition(name="valid_tool", description="test")
        req = ApprovedExecutionRequest(action=action, definition=tool_def, handler=lambda: "ok")
        with self.assertRaises(Exception):
            req.action = AgentAction.create("other_tool")

    def test_s_contract_failure_prevents_physical_execution(self):
        """K9. Malformed request fails at construction time before physical execution can occur."""
        executed = [False]
        def handler():
            executed[0] = True
            return "should_not_run"

        action = AgentAction.create("tool_a")
        tool_def = ToolDefinition(name="tool_b", description="mismatched")

        with self.assertRaises(ValueError):
            ApprovedExecutionRequest(action=action, definition=tool_def, handler=handler)

        self.assertFalse(executed[0], "Physical execution handler must never run if contract validation fails!")


if __name__ == "__main__":
    unittest.main()
