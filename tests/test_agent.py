import tempfile
import unittest
from pathlib import Path

from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.models.base import ModelResponse, ToolCall
from ada.security.capabilities import Capability
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.base import Tool
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry


class FakeModel:
    model = "fake"

    def __init__(self):
        self.calls = 0

    def complete(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            return ModelResponse(tool_calls=(ToolCall("1", "echo", {"value": "ok"}),))
        return ModelResponse(text="done")


class MultiToolModel:
    model = "fake"

    def __init__(self):
        self.calls = 0

    def complete(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            return ModelResponse(tool_calls=(ToolCall("1", "echo", {"value": "a"}), ToolCall("2", "echo", {"value": "b"})))
        return ModelResponse(text="both done")


class AgentTests(unittest.TestCase):
    def test_loop_executes_tool_then_completes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = ToolRegistry()
            registry.register(Tool("echo", "echo", {"type": "object"}, Capability.READ_FILES, lambda value: value))
            policy = Policy(root, capabilities=frozenset({Capability.READ_FILES}))
            dispatcher = ToolDispatcher(registry, policy, ApprovalManager(), AuditLog(root / "audit.jsonl"))
            loop = AgentLoop(FakeModel(), dispatcher, str(root), max_iterations=3)
            self.assertEqual(loop.run("do it"), "done")

    def test_cancelled_state_stops(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = ToolRegistry()
            dispatcher = ToolDispatcher(registry, Policy(root), ApprovalManager(), AuditLog(root / "audit.jsonl"))
            state = AgentState(cancelled=True)
            loop = AgentLoop(FakeModel(), dispatcher, str(root))
            self.assertIn("cancelada", loop.run("stop", state))

    def test_loop_executes_multiple_tool_calls_in_one_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = ToolRegistry()
            registry.register(Tool("echo", "echo", {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"], "additionalProperties": False}, Capability.READ_FILES, lambda value: value))
            policy = Policy(root, capabilities=frozenset({Capability.READ_FILES}))
            dispatcher = ToolDispatcher(registry, policy, ApprovalManager(), AuditLog(root / "audit.jsonl"))
            loop = AgentLoop(MultiToolModel(), dispatcher, str(root), max_iterations=3)
            self.assertEqual(loop.run("do both"), "both done")

    def test_cancellation_mid_execution_prevents_subsequent_physical_actions(self):
        """Cancellation requested mid-flow halts loop and prevents any subsequent physical tool action."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executed_actions = []
            state = AgentState()

            def action_first(value: str):
                executed_actions.append(f"first:{value}")
                state.cancel()
                return "first_done"

            def action_second(value: str):
                executed_actions.append(f"second:{value}")
                return "second_done"

            registry = ToolRegistry()
            registry.register(Tool("action_first", "first", {"type": "object"}, Capability.READ_FILES, action_first))
            registry.register(Tool("action_second", "second", {"type": "object"}, Capability.READ_FILES, action_second))

            policy = Policy(root, capabilities=frozenset({Capability.READ_FILES}))
            dispatcher = ToolDispatcher(registry, policy, ApprovalManager(), AuditLog(root / "audit.jsonl"))

            class SequentialModel:
                model = "fake"
                def __init__(self):
                    self.turn = 0

                def complete(self, messages, tools):
                    self.turn += 1
                    if self.turn == 1:
                        return ModelResponse(tool_calls=(ToolCall("1", "action_first", {"value": "a"}),))
                    return ModelResponse(tool_calls=(ToolCall("2", "action_second", {"value": "b"}),))

            model = SequentialModel()
            loop = AgentLoop(model, dispatcher, str(root), max_iterations=5)

            result = loop.run("execute sequence", state)
            self.assertIn("cancelada", result)
            self.assertIsNotNone(state.termination)
            self.assertEqual(state.termination.reason, "cancelled")
            self.assertIn("first:a", executed_actions)
            self.assertNotIn("second:b", executed_actions)
            self.assertEqual(len(executed_actions), 1)
            self.assertEqual(model.turn, 1)
