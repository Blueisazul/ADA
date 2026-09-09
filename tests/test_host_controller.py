"""
Tests for ADA 0.4 Phase 3: HostController / Host Boundary.
Verifies HostController API facade, HostResult DTO, Session lifecycle,
multi-turn persistence, ExecutionRouter encapsulation, and cooperative cancellation.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from ada.agent.loop import AgentLoop
from ada.core.controller import HostController, HostResult
from ada.core.router import ExecutionRouter
from ada.domain.session import SessionState
from ada.models.base import ModelProvider, ModelResponse, ToolCall
from ada.orchestrator import PlanDrivenOrchestrator
from ada.security.permissions import Capability, Policy
from ada.sessions.models import Session
from ada.sessions.sqlite import SQLiteSessionStore
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.base import Tool
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry


class TestHostController(unittest.TestCase):
    """Test suite for HostController boundary facade."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()

        # Build mock LLM provider & core components
        self.mock_model = MagicMock(spec=ModelProvider)
        self.registry = ToolRegistry()
        self.registry.register(
            Tool("read_files", "Read text files", {}, Capability.READ_FILES, lambda paths: "hello from file")
        )
        self.policy = Policy(workspace_root=self.workspace, capabilities=frozenset({Capability.READ_FILES}))
        self.approvals = ApprovalManager()
        self.audit = AuditLog(self.workspace / "audit.jsonl")
        self.dispatcher = ToolDispatcher(self.registry, self.policy, self.approvals, self.audit)

        self.loop = AgentLoop(model=self.mock_model, dispatcher=self.dispatcher, workspace=str(self.workspace))
        self.orchestrator = MagicMock(spec=PlanDrivenOrchestrator)

        self.router = ExecutionRouter(loop=self.loop, orchestrator=self.orchestrator)
        self.session_store = SQLiteSessionStore(self.workspace / ".ada/sessions.sqlite3")

        self.controller = HostController(
            workspace_path=self.workspace,
            router=self.router,
            session_store=self.session_store,
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_1_start_session_creates_and_persists_session(self):
        """1. start_session creates a new SessionState and saves it in SessionStore."""
        state = self.controller.start_session(session_id="test_sess_1", mode="CODE")
        self.assertIsInstance(state, SessionState)
        self.assertEqual(state.session_id, "test_sess_1")
        self.assertEqual(state.active_mode, "CODE")
        self.assertIn("test_sess_1", self.controller.list_sessions())

    def test_2_send_message_direct_agent_flow(self):
        """2. send_message routes direct chat query to AgentLoop and returns HostResult."""
        self.mock_model.complete.return_value = ModelResponse(text="Hello! How can I help?", tool_calls=[])
        state = self.controller.start_session(session_id="test_sess_2")

        res = self.controller.send_message(session_id="test_sess_2", prompt="Hola")
        self.assertIsInstance(res, HostResult)
        self.assertEqual(res.session_id, "test_sess_2")
        self.assertTrue(res.success)
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.mode_used, "direct_agent")
        self.assertEqual(res.output, "Hello! How can I help?")

    def test_3_send_message_planned_task_flow(self):
        """3. send_message routes action query to PlanDrivenOrchestrator and returns HostResult."""
        self.orchestrator.run_planned_task.return_value = {
            "success": True,
            "completed_steps": 2,
            "failed_steps": 0,
            "revisions_count": 0,
            "step_results": [],
        }
        self.controller.start_session(session_id="test_sess_3")

        res = self.controller.send_message(session_id="test_sess_3", prompt="Crea un archivo hello.py")
        self.assertIsInstance(res, HostResult)
        self.assertEqual(res.session_id, "test_sess_3")
        self.assertTrue(res.success)
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.mode_used, "planned_orchestration")
        self.orchestrator.run_planned_task.assert_called_once()

    def test_4_multi_turn_session_preserves_conversation_history(self):
        """4. Multi-turn interactions accumulate messages across consecutive send_message calls."""
        self.mock_model.complete.side_effect = [
            ModelResponse(text="Turn 1 response", tool_calls=[]),
            ModelResponse(text="Turn 2 response", tool_calls=[]),
        ]
        self.controller.start_session(session_id="multi_turn_sess")

        res1 = self.controller.send_message("multi_turn_sess", "First message")
        self.assertTrue(res1.success)

        res2 = self.controller.send_message("multi_turn_sess", "Second message")
        self.assertTrue(res2.success)

        session_state = self.controller.get_session("multi_turn_sess")
        self.assertIsNotNone(session_state)
        messages = session_state.messages
        # Verify user and assistant turns exist in message history
        user_msgs = [m for m in messages if m.get("role") == "user"]
        assistant_msgs = [m for m in messages if m.get("role") == "assistant"]
        self.assertGreaterEqual(len(user_msgs), 2)
        self.assertGreaterEqual(len(assistant_msgs), 2)

    def test_5_cooperative_cancellation(self):
        """5. cancel_execution sets active state.cancelled = True for cooperative cancellation."""
        self.controller.start_session(session_id="cancel_sess")
        cancelled = self.controller.cancel_execution("cancel_sess")
        self.assertTrue(cancelled)

        _, active_state = self.controller._active_sessions["cancel_sess"]
        self.assertTrue(active_state.cancelled)

    def test_6_host_result_does_not_expose_core_internals(self):
        """6. HostResult is a clean DTO that does not expose AgentLoop or ModelResponse internals."""
        self.mock_model.complete.return_value = ModelResponse(text="Result text", tool_calls=[])
        self.controller.start_session(session_id="dto_sess")

        res = self.controller.send_message("dto_sess", "Hello")
        self.assertFalse(hasattr(res, "model"))
        self.assertFalse(hasattr(res, "planner"))
        self.assertFalse(hasattr(res, "dispatcher"))
        self.assertFalse(hasattr(res, "tool_calls"))

    def test_7_close_session_flushes_and_removes_active_handle(self):
        """7. close_session saves state and removes session from active memory."""
        self.controller.start_session(session_id="close_sess")
        self.assertIn("close_sess", self.controller._active_sessions)

        self.controller.close_session("close_sess")
        self.assertNotIn("close_sess", self.controller._active_sessions)
        self.assertIn("close_sess", self.controller.list_sessions())


if __name__ == "__main__":
    unittest.main()
