"""
Tests for ADA 0.4 Phase 2: Agent + Runtime Separation.
Verifies the boundary between decision (Agent) and physical execution (Runtime).
"""

import unittest
from unittest.mock import MagicMock
import tempfile
import shutil
from pathlib import Path

from ada.runtime.action import AgentAction, RuntimeObservation
from ada.runtime.protocol import RuntimeProtocol
from ada.runtime.process import LocalRuntime
from ada.agent.loop import AgentLoop
from ada.models.base import ModelProvider, ModelResponse, ToolCall
from ada.tools.registry import ToolRegistry
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.base import Tool
from ada.security.permissions import Policy, Capability
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog


from ada.runtime.action import ApprovedExecutionRequest


class DummyRuntime(RuntimeProtocol):
    """Mock runtime for testing Agent action production without physical execution."""

    def __init__(self, definitions_list=None):
        self._definitions = definitions_list or []
        self.executed_actions = []

    def definitions(self):
        return self._definitions

    def execute_approved(self, request: ApprovedExecutionRequest, cancellation_signal=None) -> RuntimeObservation:
        action = request.action
        self.executed_actions.append(action)
        return RuntimeObservation(
            action_id=action.action_id,
            tool_name=action.tool_name,
            success=True,
            output=f"Executed {action.tool_name} with {action.arguments}",
        )

    def execute_action(self, action: AgentAction, cancellation_signal=None) -> RuntimeObservation:
        self.executed_actions.append(action)
        return RuntimeObservation(
            action_id=action.action_id,
            tool_name=action.tool_name,
            success=True,
            output=f"Executed {action.tool_name} with {action.arguments}",
        )


class TestAgentRuntimeSeparation(unittest.TestCase):
    """Test suite verifying Agent / Runtime separation boundaries."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()

        # Wire up a standard ToolRegistry & ToolDispatcher
        self.registry = ToolRegistry()
        self.policy = Policy(workspace_root=self.workspace, capabilities=frozenset({Capability.READ_FILES}))
        self.approvals = ApprovalManager()
        self.audit = AuditLog(self.workspace / "audit.jsonl")
        self.dispatcher = ToolDispatcher(self.registry, self.policy, self.approvals, self.audit)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_1_agent_produces_action(self):
        """1. Agent produces AgentAction without physical execution."""
        mock_model = MagicMock(spec=ModelProvider)
        mock_model.complete.side_effect = [
            ModelResponse(text="", tool_calls=[ToolCall("call_1", "read_files", {"paths": ["test.txt"]})]),
            ModelResponse(text="Done reading", tool_calls=[]),
        ]
        dummy_runtime = DummyRuntime([{"name": "read_files"}])
        loop = AgentLoop(model=mock_model, workspace=str(self.workspace), runtime=dummy_runtime)

        result = loop.run("Read test.txt")
        self.assertEqual(result, "Done reading")
        self.assertEqual(len(dummy_runtime.executed_actions), 1)

        action = dummy_runtime.executed_actions[0]
        self.assertIsInstance(action, AgentAction)
        self.assertEqual(action.action_id, "call_1")
        self.assertEqual(action.tool_name, "read_files")
        self.assertEqual(action.arguments, {"paths": ["test.txt"]})

    def test_2_runtime_executes_action(self):
        """2. Runtime receives AgentAction and returns RuntimeObservation."""
        self.registry.register(
            Tool("read_files", "Read files", {}, Capability.READ_FILES, lambda paths: "file content")
        )
        runtime = LocalRuntime(self.dispatcher)
        action = AgentAction.create("read_files", {"paths": ["test.txt"]}, action_id="act_100")

        obs = runtime.execute_action(action)
        self.assertIsInstance(obs, RuntimeObservation)
        self.assertEqual(obs.action_id, "act_100")
        self.assertEqual(obs.tool_name, "read_files")
        self.assertTrue(obs.success)
        self.assertEqual(obs.output, "file content")
        self.assertGreaterEqual(obs.duration_ms, 0.0)

    def test_3_runtime_does_not_depend_on_llm(self):
        """3. Runtime does not import or depend on ModelProvider/LLM/Planner."""
        runtime = LocalRuntime(self.dispatcher)
        self.assertFalse(hasattr(runtime, "model"))
        self.assertFalse(hasattr(runtime, "planner"))
        self.assertFalse(hasattr(runtime, "complete"))

    def test_4_agent_loop_does_not_execute_subprocess_directly(self):
        """4. AgentLoop delegates execution strictly to RuntimeProtocol."""
        mock_model = MagicMock(spec=ModelProvider)
        mock_model.complete.side_effect = [
            ModelResponse(text="", tool_calls=[ToolCall("c1", "shell", {"executable": "echo"})]),
            ModelResponse(text="Echo complete", tool_calls=[]),
        ]
        dummy_runtime = DummyRuntime([{"name": "shell"}])
        loop = AgentLoop(model=mock_model, workspace=str(self.workspace), runtime=dummy_runtime)

        loop.run("Run echo")
        self.assertEqual(len(dummy_runtime.executed_actions), 1)
        self.assertEqual(dummy_runtime.executed_actions[0].tool_name, "shell")

    def test_5_runtime_error_boundary(self):
        """5. Execution errors in Runtime produce RuntimeObservation(success=False)."""
        runtime = LocalRuntime(self.dispatcher)
        # Calling an unregistered tool in dispatcher
        action = AgentAction.create("unknown_tool", {}, action_id="act_err")
        obs = runtime.execute_action(action)

        self.assertIsInstance(obs, RuntimeObservation)
        self.assertEqual(obs.action_id, "act_err")
        self.assertFalse(obs.success)
        self.assertEqual(obs.output, "")
        self.assertIsNotNone(obs.error)
        self.assertIn(obs.error_type, ("KeyError", "UnknownToolError"))

    def test_6_agent_error_recovery(self):
        """6. Agent receives error observation and decides next turn recovery."""
        mock_model = MagicMock(spec=ModelProvider)
        mock_model.complete.side_effect = [
            ModelResponse(text="", tool_calls=[ToolCall("c_err", "unregistered_tool", {})]),
            ModelResponse(text="Recovered from tool error", tool_calls=[]),
        ]
        loop = AgentLoop(model=mock_model, dispatcher=self.dispatcher, workspace=str(self.workspace))
        res = loop.run("Try tool")

        self.assertEqual(res, "Recovered from tool error")
        self.assertEqual(mock_model.complete.call_count, 2)

    def test_7_agent_loop_backward_compatibility(self):
        """7. AgentLoop maintains backward compatibility when passed legacy ToolDispatcher."""
        loop = AgentLoop(model=MagicMock(), dispatcher=self.dispatcher, workspace=str(self.workspace))
        self.assertIsInstance(loop.runtime, LocalRuntime)
        self.assertEqual(loop.dispatcher, self.dispatcher)

    def test_8_tool_dispatcher_behind_runtime(self):
        """8. ToolDispatcher is executed strictly behind Runtime layer."""
        self.registry.register(
            Tool("read_files", "Read files", {}, Capability.READ_FILES, lambda paths: "hello world")
        )
        runtime = LocalRuntime(self.dispatcher)
        action = AgentAction.create("read_files", {"paths": ["a.txt"]})
        obs = runtime.execute_action(action)
        self.assertTrue(obs.success)
        self.assertEqual(obs.output, "hello world")

    def test_9_action_observation_matching_id(self):
        """9. AgentAction and RuntimeObservation preserve matching action_id."""
        action = AgentAction.create("any_tool", action_id="custom_id_999")
        runtime = LocalRuntime(self.dispatcher)
        obs = runtime.execute_action(action)
        self.assertEqual(action.action_id, obs.action_id)
        self.assertEqual(obs.action_id, "custom_id_999")

    def test_10_real_tool_calling_flow(self):
        """10. Full flow traversal: Agent -> Action -> Runtime -> Tool -> Observation -> Agent."""
        self.registry.register(
            Tool("read_files", "Read text files", {}, Capability.READ_FILES, lambda paths: "Content of file.txt")
        )
        mock_model = MagicMock(spec=ModelProvider)
        mock_model.complete.side_effect = [
            ModelResponse(text="", tool_calls=[ToolCall("call_10", "read_files", {"paths": ["file.txt"]})]),
            ModelResponse(text="File content was: Content of file.txt", tool_calls=[]),
        ]
        loop = AgentLoop(model=mock_model, dispatcher=self.dispatcher, workspace=str(self.workspace))
        res = loop.run("Please read file.txt")

        self.assertEqual(res, "File content was: Content of file.txt")
        self.assertEqual(mock_model.complete.call_count, 2)


if __name__ == "__main__":
    unittest.main()
