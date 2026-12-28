"""
Tests for ADA 0.4 Phase 4: EventStream / In-Memory Event Bus.
Verifies immutable Event DTOs, synchronous Pub/Sub, session isolation,
subscriber exception isolation, and legacy on_event adapter integration.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from ada.agent.events import AgentEvent
from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.core.controller import HostController, HostResult
from ada.core.router import ExecutionRouter
from ada.events.models import Event
from ada.events.stream import EventStream, SubscriptionHandle
from ada.events.types import EventType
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


class TestEventStream(unittest.TestCase):
    """Test suite for EventStream pub/sub event bus."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()
        self.stream = EventStream()

        self.mock_model = MagicMock(spec=ModelProvider)
        self.registry = ToolRegistry()
        self.registry.register(
            Tool("read_files", "Read text files", {}, Capability.READ_FILES, lambda paths: "content of file")
        )
        self.policy = Policy(workspace_root=self.workspace, capabilities=frozenset({Capability.READ_FILES}))
        self.approvals = ApprovalManager()
        self.audit = AuditLog(self.workspace / "audit.jsonl")
        self.dispatcher = ToolDispatcher(self.registry, self.policy, self.approvals, self.audit)

        self.loop = AgentLoop(
            model=self.mock_model,
            dispatcher=self.dispatcher,
            workspace=str(self.workspace),
            event_stream=self.stream,
        )
        self.orchestrator = MagicMock(spec=PlanDrivenOrchestrator)
        self.router = ExecutionRouter(loop=self.loop, orchestrator=self.orchestrator)
        self.session_store = SQLiteSessionStore(self.workspace / ".ada/sessions.sqlite3")

        self.controller = HostController(
            workspace_path=self.workspace,
            router=self.router,
            session_store=self.session_store,
            event_stream=self.stream,
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_1_event_immutability(self):
        """1. Event is a frozen dataclass with serializable primitive payload."""
        evt = Event.create(session_id="sess_1", event_type=EventType.TOOL_CALL, payload={"tool_name": "read_files"})
        self.assertEqual(evt.session_id, "sess_1")
        self.assertEqual(evt.type, EventType.TOOL_CALL)
        self.assertEqual(evt.payload["tool_name"], "read_files")

        with self.assertRaises(AttributeError):
            evt.session_id = "modified_id"

    def test_2_publish_to_single_subscriber(self):
        """2. EventStream delivers published Event to registered subscriber."""
        received = []
        self.stream.subscribe(lambda e: received.append(e), session_id="sess_2")

        evt = Event.create(session_id="sess_2", event_type=EventType.STEP_START)
        self.stream.publish(evt)

        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].session_id, "sess_2")

    def test_3_multiple_subscribers(self):
        """3. EventStream delivers events to all subscribers registered for the session."""
        rec1, rec2 = [], []
        self.stream.subscribe(lambda e: rec1.append(e), session_id="sess_3")
        self.stream.subscribe(lambda e: rec2.append(e), session_id="sess_3")

        evt = Event.create(session_id="sess_3", event_type=EventType.STEP_COMPLETE)
        self.stream.publish(evt)

        self.assertEqual(len(rec1), 1)
        self.assertEqual(len(rec2), 1)

    def test_4_deterministic_fifo_ordering(self):
        """4. EventStream delivers published events in strict FIFO order."""
        log = []
        self.stream.subscribe(lambda e: log.append(f"sub1:{e.type.value}"), session_id="sess_4")
        self.stream.subscribe(lambda e: log.append(f"sub2:{e.type.value}"), session_id="sess_4")

        self.stream.publish(Event.create("sess_4", EventType.STEP_START))
        self.stream.publish(Event.create("sess_4", EventType.STEP_COMPLETE))

        expected = ["sub1:step_start", "sub2:step_start", "sub1:step_complete", "sub2:step_complete"]
        self.assertEqual(log, expected)

    def test_5_session_id_filtering(self):
        """5. Subscribers registered for session A do not receive events from session B."""
        rec_a, rec_b = [], []
        self.stream.subscribe(lambda e: rec_a.append(e), session_id="sess_A")
        self.stream.subscribe(lambda e: rec_b.append(e), session_id="sess_B")

        self.stream.publish(Event.create("sess_A", EventType.STEP_START))
        self.assertEqual(len(rec_a), 1)
        self.assertEqual(len(rec_b), 0)

    def test_6_global_subscriber(self):
        """6. Global subscriber (session_id=None) receives events from all sessions."""
        global_rec = []
        self.stream.subscribe(lambda e: global_rec.append(e), session_id=None)

        self.stream.publish(Event.create("sess_A", EventType.STEP_START))
        self.stream.publish(Event.create("sess_B", EventType.STEP_START))

        self.assertEqual(len(global_rec), 2)

    def test_7_subscriber_exception_isolation(self):
        """7. Failing subscriber exception is caught and does not block other subscribers or core."""
        def faulty_sub(e):
            raise RuntimeError("Failing UI subscriber")

        rec_ok = []
        self.stream.subscribe(faulty_sub, session_id="sess_7")
        self.stream.subscribe(lambda e: rec_ok.append(e), session_id="sess_7")

        # Publishing should not raise
        self.stream.publish(Event.create("sess_7", EventType.STEP_START))
        self.assertEqual(len(rec_ok), 1)

    def test_8_unsubscribe(self):
        """8. Unsubscribing a handle removes callback from delivery list."""
        rec = []
        handle = self.stream.subscribe(lambda e: rec.append(e), session_id="sess_8")

        self.stream.publish(Event.create("sess_8", EventType.STEP_START))
        self.assertEqual(len(rec), 1)

        self.stream.unsubscribe(handle)
        self.stream.publish(Event.create("sess_8", EventType.STEP_COMPLETE))
        self.assertEqual(len(rec), 1)

    def test_9_serializable_primitive_payload(self):
        """9. Event payload contains primitive data without internal object leaks."""
        evt = Event.create(
            session_id="sess_9",
            event_type=EventType.TOOL_CALL,
            payload={"tool_name": "read_files", "arguments": {"paths": ["a.txt"]}, "count": 1},
        )
        for val in evt.payload.values():
            self.assertIsInstance(val, (str, int, float, bool, list, dict))

    def test_10_agent_loop_publishes_events(self):
        """10. AgentLoop execution emits canonical events to EventStream."""
        events = []
        self.stream.subscribe(lambda e: events.append(e), session_id="loop_sess")

        self.mock_model.complete.return_value = ModelResponse(text="Done", tool_calls=[])
        state = self.controller.start_session(session_id="loop_sess")

        res = self.controller.send_message("loop_sess", "Hi")
        self.assertTrue(res.success)
        self.assertGreater(len(events), 0)

        types = [e.type for e in events]
        self.assertIn(EventType.SESSION_STARTED, types)
        self.assertIn(EventType.MESSAGE_RECEIVED, types)

    def test_11_legacy_on_event_adapter_compatibility(self):
        """11. Legacy on_event callback receives legacy AgentEvent via EventStream adapter exactly once per event (no duplicates)."""
        legacy_events = []
        stream_events = []

        def show_legacy(event: AgentEvent):
            legacy_events.append(event)

        self.mock_model.complete.return_value = ModelResponse(text="Done", tool_calls=[])
        state = self.controller.start_session(session_id="legacy_sess")

        self.stream.subscribe(lambda e: stream_events.append(e), session_id="legacy_sess")
        res = self.controller.send_message("legacy_sess", "Hi", on_event=show_legacy)
        self.assertTrue(res.success)

        # Confirm 1-to-1 match between EventStream events and legacy adapted events (NO DUPLICATES)
        self.assertEqual(len(legacy_events), len(stream_events))
        for legacy_evt, stream_evt in zip(legacy_events, stream_events):
            self.assertEqual(legacy_evt.type, stream_evt.type.value)

    def test_12_session_isolation_multi_session(self):
        """12. Session isolation across multiple active sessions."""
        rec_s1, rec_s2 = [], []
        self.controller.subscribe(lambda e: rec_s1.append(e), session_id="s1")
        self.controller.subscribe(lambda e: rec_s2.append(e), session_id="s2")

        self.mock_model.complete.return_value = ModelResponse(text="Res", tool_calls=[])

        self.controller.start_session("s1")
        self.controller.send_message("s1", "Hello S1")

        self.controller.start_session("s2")
        self.controller.send_message("s2", "Hello S2")

        self.assertGreater(len(rec_s1), 0)
        self.assertGreater(len(rec_s2), 0)

        # Confirm s1 subscribers only got s1 events
        for e in rec_s1:
            self.assertEqual(e.session_id, "s1")

        # Confirm s2 subscribers only got s2 events
        for e in rec_s2:
            self.assertEqual(e.session_id, "s2")

    def test_13_orchestrator_publishes_events(self):
        """13. Orchestrator execution emits STEP_START, VERIFICATION_PASS/FAIL, STATE_CHANGE."""
        events = []
        self.stream.subscribe(lambda e: events.append(e), session_id="orch_sess")

        from ada.planning.models import StructuredPlan, PlanStep, PlanState, PlanStepState
        from ada.planning.planner import QwenPlanner
        from ada.planning.validator import PlanValidator
        from ada.runtime import LocalRuntime
        from ada.verification.engine import VerificationEngine

        dispatcher = ToolDispatcher(registry=self.registry, policy=self.policy, approvals=ApprovalManager(), audit=AuditLog(self.workspace / "audit.log"))
        runtime = LocalRuntime(dispatcher=dispatcher)
        agent_loop = AgentLoop(model=self.mock_model, runtime=runtime, event_stream=self.stream)
        mock_planner = MagicMock(spec=QwenPlanner)
        mock_planner.plan.return_value = StructuredPlan(
            plan_id="plan1",
            goal="Do task",
            steps=[PlanStep(id="step1", objective="Read something", affected_paths=[], status=PlanStepState.PENDING)],
            state=PlanState.DRAFT,
        )
        mock_validator = MagicMock(spec=PlanValidator)
        verification_engine = VerificationEngine()

        orchestrator = PlanDrivenOrchestrator(
            planner=mock_planner,
            agent_loop=agent_loop,
            verification_engine=verification_engine,
            validator=mock_validator,
            workspace=self.workspace,
            event_stream=self.stream,
        )

        self.mock_model.complete.return_value = ModelResponse(text="Done step1", tool_calls=[])
        state = AgentState(session_id="orch_sess")
        (self.workspace / "ok.txt").write_text("ok", encoding="utf-8")
        from ada.verification.engine import VerificationSpec, FileExistsCheck
        res = orchestrator.run_planned_task(
            "Do task",
            state=state,
            verification_specs={"step1": VerificationSpec([FileExistsCheck("ok.txt")])},
        )
        self.assertTrue(res.success)
        self.assertGreater(len(events), 0)

        types = [e.type for e in events]
        self.assertIn(EventType.STATE_CHANGE, types)
        self.assertIn(EventType.STEP_START, types)
        self.assertIn(EventType.STEP_COMPLETE, types)
        self.assertIn(EventType.VERIFICATION_PASS, types)

    def test_14_exact_tool_event_counts(self):
        """14. Single tool call execution emits exactly TOOL_CALL x1 and TOOL_RESULT x1."""
        events = []
        self.stream.subscribe(lambda e: events.append(e), session_id="tool_sess")

        from ada.runtime import LocalRuntime
        dispatcher = ToolDispatcher(registry=self.registry, policy=self.policy, approvals=ApprovalManager(), audit=AuditLog(self.workspace / "audit.log"))
        runtime = LocalRuntime(dispatcher=dispatcher)
        agent_loop = AgentLoop(model=self.mock_model, runtime=runtime, event_stream=self.stream)

        # Mock model to return a tool call then finish
        self.mock_model.complete.side_effect = [
            ModelResponse(text="Calling tool", tool_calls=[ToolCall(id="tc1", name="read_files", arguments={"paths": ["a.txt"]})]),
            ModelResponse(text="Finished", tool_calls=[]),
        ]

        state = AgentState(session_id="tool_sess")
        res = agent_loop.run("Read file", state=state)
        self.assertEqual(res, "Finished")

        tool_calls = [e for e in events if e.type == EventType.TOOL_CALL]
        tool_results = [e for e in events if e.type == EventType.TOOL_RESULT]
        tool_errors = [e for e in events if e.type == EventType.TOOL_ERROR]

        self.assertEqual(len(tool_calls), 1)
        self.assertEqual(len(tool_results), 1)
        self.assertEqual(len(tool_errors), 0)

    def test_15_exact_step_and_verification_counts(self):
        """15. Single step orchestration emits exactly STEP_START x1, VERIFICATION_PASS x1, STEP_COMPLETE x1."""
        events = []
        self.stream.subscribe(lambda e: events.append(e), session_id="exact_orch")

        from ada.planning.models import StructuredPlan, PlanStep, PlanState, PlanStepState
        from ada.planning.planner import QwenPlanner
        from ada.planning.validator import PlanValidator
        from ada.runtime import LocalRuntime
        from ada.verification.engine import VerificationEngine

        dispatcher = ToolDispatcher(registry=self.registry, policy=self.policy, approvals=ApprovalManager(), audit=AuditLog(self.workspace / "audit.log"))
        runtime = LocalRuntime(dispatcher=dispatcher)
        agent_loop = AgentLoop(model=self.mock_model, runtime=runtime, event_stream=self.stream)
        mock_planner = MagicMock(spec=QwenPlanner)
        mock_planner.plan.return_value = StructuredPlan(
            plan_id="p1",
            goal="Task",
            steps=[PlanStep(id="s1", objective="Obj", affected_paths=[], status=PlanStepState.PENDING)],
            state=PlanState.DRAFT,
        )

        orchestrator = PlanDrivenOrchestrator(
            planner=mock_planner,
            agent_loop=agent_loop,
            verification_engine=VerificationEngine(),
            validator=MagicMock(spec=PlanValidator),
            workspace=self.workspace,
            event_stream=self.stream,
        )

        self.mock_model.complete.return_value = ModelResponse(text="Done s1", tool_calls=[])
        state = AgentState(session_id="exact_orch")
        (self.workspace / "ok.txt").write_text("ok", encoding="utf-8")
        from ada.verification.engine import VerificationSpec, FileExistsCheck
        res = orchestrator.run_planned_task(
            "Task",
            state=state,
            verification_specs={"s1": VerificationSpec([FileExistsCheck("ok.txt")])},
        )
        self.assertTrue(res.success)

        step_starts = [e for e in events if e.type == EventType.STEP_START]
        step_completes = [e for e in events if e.type == EventType.STEP_COMPLETE]
        verif_passes = [e for e in events if e.type == EventType.VERIFICATION_PASS]

        self.assertEqual(len(step_starts), 1)
        self.assertEqual(len(step_completes), 1)
        self.assertEqual(len(verif_passes), 1)


if __name__ == "__main__":
    unittest.main()
