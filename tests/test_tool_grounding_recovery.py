import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ada.agent.context import build_system_prompt
from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.models.base import ModelProvider, ModelResponse, ToolCall
from ada.models.ollama import OllamaProvider
from ada.models.router import ModelRouter
from ada.models.registry import create_provider
from ada.security.capabilities import Capability
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.base import Tool
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry


class ToolGroundingAndRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        self.policy = Policy(self.workspace, capabilities=frozenset(Capability))
        self.registry = ToolRegistry()
        self.registry.register(
            Tool("list_files", "List files", {}, Capability.READ_FILES, lambda path="": ["app.py", "test_app.py"])
        )
        self.registry.register(
            Tool("read_files", "Read files", {}, Capability.READ_FILES, lambda paths=(): "file content")
        )
        self.audit = AuditLog(self.workspace / "audit.jsonl")
        self.approvals = ApprovalManager(lambda _: True)
        self.dispatcher = ToolDispatcher(self.registry, self.policy, self.approvals, self.audit)

    def tearDown(self):
        self.tmp.cleanup()

    def test_1_system_prompt_tool_grounding_rules(self):
        prompt = build_system_prompt(self.workspace)
        self.assertIn("TOOL EXECUTION RULES", prompt)
        self.assertIn("DO NOT invent or call unregistered tool names", prompt)
        self.assertIn("list_files", prompt)
        self.assertIn("run_tests", prompt)

    def test_2_unregistered_tool_call_produces_visible_error_message(self):
        mock_model = MagicMock(spec=ModelProvider)
        mock_model.model = "qwen3:8b"
        
        # Turn 1: model attempts unregistered tool 'exec'
        resp1 = ModelResponse(
            text="",
            tool_calls=(ToolCall(id="call_1", name="exec", arguments={"cmd": "ls"}),),
            finish_reason="tool_calls",
        )
        # Turn 2: model recovers and finishes
        resp2 = ModelResponse(text="Recovered answer", finish_reason="stop")
        mock_model.complete.side_effect = [resp1, resp2]

        loop = AgentLoop(mock_model, self.dispatcher, str(self.workspace))
        state = AgentState()
        res = loop.run("Inspect workspace", state=state)

        self.assertEqual(res, "Recovered answer")
        tool_msgs = [m for m in state.messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertIn("Tool 'exec' is not registered in ToolRegistry", tool_msgs[0]["content"])

    def test_3_agent_loop_continues_after_tool_error(self):
        mock_model = MagicMock(spec=ModelProvider)
        mock_model.model = "qwen3:8b"
        resp1 = ModelResponse(
            text="",
            tool_calls=(ToolCall(id="call_1", name="invalid_tool", arguments={}),),
            finish_reason="tool_calls",
        )
        resp2 = ModelResponse(text="Execution continued", finish_reason="stop")
        mock_model.complete.side_effect = [resp1, resp2]

        loop = AgentLoop(mock_model, self.dispatcher, str(self.workspace))
        state = AgentState()
        res = loop.run("Test prompt", state=state)

        self.assertEqual(res, "Execution continued")
        self.assertEqual(mock_model.complete.call_count, 2)

    def test_4_second_valid_tool_call_executes_after_initial_error(self):
        mock_model = MagicMock(spec=ModelProvider)
        mock_model.model = "qwen3:8b"
        resp1 = ModelResponse(
            text="",
            tool_calls=(ToolCall(id="call_1", name="bash", arguments={}),),
            finish_reason="tool_calls",
        )
        resp2 = ModelResponse(
            text="",
            tool_calls=(ToolCall(id="call_2", name="list_files", arguments={}),),
            finish_reason="tool_calls",
        )
        resp3 = ModelResponse(text="Found app.py", finish_reason="stop")
        mock_model.complete.side_effect = [resp1, resp2, resp3]

        loop = AgentLoop(mock_model, self.dispatcher, str(self.workspace))
        state = AgentState()
        res = loop.run("List files", state=state)

        self.assertEqual(res, "Found app.py")
        self.assertEqual(mock_model.complete.call_count, 3)
        tool_msgs = [m for m in state.messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 2)
        self.assertIn("ERROR", tool_msgs[0]["content"])
        self.assertIn("app.py", tool_msgs[1]["content"])

    def test_5_valid_tool_call_executes_normally(self):
        mock_model = MagicMock(spec=ModelProvider)
        mock_model.model = "qwen3:8b"
        resp1 = ModelResponse(
            text="",
            tool_calls=(ToolCall(id="call_1", name="list_files", arguments={}),),
            finish_reason="tool_calls",
        )
        resp2 = ModelResponse(text="Listed 2 files", finish_reason="stop")
        mock_model.complete.side_effect = [resp1, resp2]

        loop = AgentLoop(mock_model, self.dispatcher, str(self.workspace))
        state = AgentState()
        res = loop.run("List workspace", state=state)

        self.assertEqual(res, "Listed 2 files")
        tool_msgs = [m for m in state.messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertIn("app.py", tool_msgs[0]["content"])

    def test_6_local_provider_unbroken(self):
        provider = create_provider("ollama-local", "qwen3:8b")
        self.assertIsInstance(provider, OllamaProvider)
        self.assertEqual(provider.base_url, "http://localhost:11434/v1")

    def test_7_cloud_provider_unbroken(self):
        provider = create_provider("ollama-cloud", "gpt-oss:20b", api_key="secret-key")
        self.assertIsInstance(provider, OllamaProvider)
        self.assertEqual(provider.base_url, "https://ollama.com/v1")
        self.assertEqual(provider.api_key, "secret-key")

    def test_8_auto_fallback_router_unbroken(self):
        local_mock = MagicMock(spec=ModelProvider)
        local_mock.model = "qwen3:8b"
        local_mock.check_connection.side_effect = Exception("Local down")

        cloud_mock = MagicMock(spec=ModelProvider)
        cloud_mock.model = "gpt-oss:20b"
        cloud_mock.check_connection.return_value = None
        cloud_mock.complete.return_value = ModelResponse(text="Cloud auto text")

        router = ModelRouter(mode="auto", local_provider=local_mock, cloud_provider=cloud_mock)
        res = router.complete([{"role": "user", "content": "Hi"}], tools=[])
        self.assertEqual(res.text, "Cloud auto text")


if __name__ == "__main__":
    unittest.main()
