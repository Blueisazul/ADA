"""
Real E2E Integration Test for ADA 0.4 Phase 4: EventStream / Event Bus.
Executes on an isolated temporary workspace outside the repository.
Validates end-to-end traversal:
User -> HostController -> Agent/Orchestrator -> EventStream -> Subscriber -> Tool/Execution -> Result
"""

import os
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path

from ada.core.controller import HostController, HostResult
from ada.events import Event, EventType


import pytest


class TestEventStreamE2E(unittest.TestCase):
    """Real E2E test verifying EventStream end-to-end event propagation."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    @pytest.mark.ollama
    def test_real_ollama_qwen3_event_stream_e2e_flow(self):
        """Full E2E traversal verifying real-time EventStream pub/sub during execution."""
        # 1. Check local Ollama daemon availability
        try:
            req = urllib.request.Request("http://localhost:11434/api/tags")
            with urllib.request.urlopen(req, timeout=2.0) as res:
                if res.status != 200:
                    self.skipTest("OLLAMA_UNAVAILABLE: Ollama HTTP status error")
        except Exception as ex:
            self.skipTest(f"OLLAMA_UNAVAILABLE: {ex}")

        # 2. Prepare isolated workspace file
        sample_file = self.workspace / "sample.txt"
        sample_file.write_text("Initial text", encoding="utf-8")

        os.environ["ADA_PROVIDER"] = "ollama"
        os.environ["ADA_MODEL"] = "qwen3:8b"

        # 3. Instantiate HostController
        controller = HostController(
            workspace_path=self.workspace,
            approval_callback=lambda _: True,
        )

        session_state = controller.start_session()
        sid = session_state.session_id

        # 4. Subscribe to EventStream for this session
        captured_events = []
        controller.subscribe(lambda evt: captured_events.append(evt), session_id=sid)

        # 5. Send message requiring tool invocation
        prompt = "Use apply_patch to change the text in sample.txt from 'Initial text' to 'EventStream Active'."
        res: HostResult = controller.send_message(
            session_id=sid,
            prompt=prompt,
        )

        # 6. Verify HostResult
        self.assertTrue(res.success)

        # 7. Verify EventStream capture
        self.assertGreater(len(captured_events), 0)
        event_types = [e.type for e in captured_events]

        # Confirm essential events were captured
        self.assertIn(EventType.MESSAGE_RECEIVED, event_types)
        self.assertIn(EventType.ROUTING_DECISION, event_types)
        self.assertIn(EventType.STEP_START, event_types)
        self.assertIn(EventType.TOOL_CALL, event_types)
        self.assertIn(EventType.TOOL_RESULT, event_types)
        self.assertIn(EventType.VERIFICATION_PASS, event_types)
        self.assertIn(EventType.SESSION_COMPLETED, event_types)

        # Confirm session isolation: all events match target session_id
        for e in captured_events:
            self.assertIsInstance(e, Event)
            self.assertEqual(e.session_id, sid)
            self.assertIsInstance(e.payload, dict)

        # 8. Verify workspace modification
        updated = sample_file.read_text(encoding="utf-8")
        self.assertIn("EventStream Active", updated)

        controller.close_session(sid)

    def test_mock_event_stream_e2e_flow(self):
        """Fast E2E traversal via HostController and EventStream using mocked ModelProvider."""
        from unittest.mock import MagicMock
        from ada.models.base import ModelProvider, ModelResponse, ToolCall
        from ada.core.router import ExecutionRouter
        from ada.agent.loop import AgentLoop
        from ada.runtime import LocalRuntime
        from ada.tools.dispatcher import ToolDispatcher
        from ada.tools.registry import ToolRegistry
        from ada.tools.base import Tool
        from ada.security.permissions import Capability, Policy
        from ada.tools.approvals import ApprovalManager
        from ada.tools.audit import AuditLog

        mock_model = MagicMock(spec=ModelProvider)
        mock_model.complete.return_value = ModelResponse(
            text="I will read file",
            tool_calls=[ToolCall(id="tc1", name="read_files", arguments={"paths": ["sample.txt"]})],
        )

        registry = ToolRegistry()
        schema = {"type": "object", "properties": {"paths": {"type": "array"}}, "required": ["paths"]}
        registry.register(Tool("read_files", "Read text files", schema, Capability.READ_FILES, lambda paths: "hello world"))
        policy = Policy(workspace_root=self.workspace, capabilities=frozenset({Capability.READ_FILES}))
        dispatcher = ToolDispatcher(registry=registry, policy=policy, approvals=ApprovalManager(), audit=AuditLog(self.workspace / "audit.log"))
        runtime = LocalRuntime(dispatcher=dispatcher)

        agent_loop = AgentLoop(model=mock_model, runtime=runtime)
        mock_orchestrator = MagicMock()

        router = ExecutionRouter(loop=agent_loop, orchestrator=mock_orchestrator)
        controller = HostController(workspace_path=self.workspace, router=router)

        captured_events = []
        s_state = controller.start_session("fast_sess")
        controller.subscribe(lambda evt: captured_events.append(evt), session_id="fast_sess")

        # Second model call finishes
        mock_model.complete.side_effect = [
            ModelResponse(text="Read file", tool_calls=[ToolCall(id="tc1", name="read_files", arguments={"paths": ["sample.txt"]})]),
            ModelResponse(text="Completed reading", tool_calls=[]),
        ]

        from ada.orchestrator import OrchestratorResult
        from ada.planning.models import StructuredPlan, PlanState
        mock_orchestrator.run_planned_task.return_value = OrchestratorResult(
            success=True,
            status=PlanState.COMPLETED,
            summary="Done mock",
            executed_plan=StructuredPlan(plan_id="p1", goal="g1"),
            step_results={},
            revisions_count=0,
        )

        res = controller.send_message("fast_sess", "hello")
        if not res.success:
            print(f"DEBUG: HostResult output={res.output!r}, status={res.status!r}, metadata={res.metadata!r}")
        self.assertTrue(res.success)
        self.assertGreater(len(captured_events), 0)

        types = [e.type for e in captured_events]
        self.assertIn(EventType.MESSAGE_RECEIVED, types)
        self.assertIn(EventType.ROUTING_DECISION, types)
        self.assertIn(EventType.TOOL_CALL, types)
        self.assertIn(EventType.TOOL_RESULT, types)
        self.assertIn(EventType.SESSION_COMPLETED, types)

        for e in captured_events:
            self.assertEqual(e.session_id, "fast_sess")


if __name__ == "__main__":
    unittest.main()

