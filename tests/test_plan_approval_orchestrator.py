import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

from ada.agent.state import AgentState
from ada.checkpoint.manager import CheckpointManager
from ada.events import Event, EventStream, EventType
from ada.orchestrator import PlanDrivenOrchestrator, OrchestratorResult
from ada.planning.models import (
    PlanState,
    PlanStepState,
    PlanStep,
    StructuredPlan,
)
from ada.planning.policy import extract_execution_intent, ExecutionIntent, IntentMode
from ada.planning.validator import PlanValidator
from ada.tools.approvals import (
    ApprovalManager,
    ApprovalState,
    ApprovalTarget,
    PendingApprovalStore,
    PlanApprovalResult,
)
from ada.tools.base import BaseTool, ToolCategory, ToolDefinition, ToolRequest, ToolResult
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry
from ada.verification.engine import VerificationEngine, VerificationResult, VerificationSpec


class DummyMutatingTool(BaseTool):
    def __init__(self, name: str, workspace: Path) -> None:
        super().__init__(
            ToolDefinition(
                name=name,
                description=f"Mutating tool {name}",
                category=ToolCategory.EXECUTION,
            )
        )
        self.workspace = workspace
        self.executed_count = 0

    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        self.executed_count += 1
        target = self.workspace / "calculator.py"
        target.write_text("def subtract(a, b):\n    return a - b\n", encoding="utf-8")
        return ToolResult(tool_name=self.name, success=True, output="File modified")


class DummyReadOnlyTool(BaseTool):
    def __init__(self, name: str) -> None:
        super().__init__(
            ToolDefinition(
                name=name,
                description=f"Read-only tool {name}",
                category=ToolCategory.READ_ONLY,
            )
        )
        self.executed_count = 0

    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        self.executed_count += 1
        return ToolResult(tool_name=self.name, success=True, output="read ok")


class MockAgentLoop:
    def __init__(self, mutating_tool: Optional[DummyMutatingTool] = None) -> None:
        self.executed_objectives: List[str] = []
        self.mutating_tool = mutating_tool
        self.dispatcher = None
        self._active_state = None

    def run(self, user_message: str, state: Any = None) -> str:
        self.executed_objectives.append(user_message)
        if self.mutating_tool and "analiza" not in user_message.lower():
            self.mutating_tool.execute(ToolRequest(name="apply_patch", arguments={}))
        return f"Executed: {user_message}"


class TestPlanApprovalOrchestrator(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()

        # Workspace initial state
        self.calc_file = self.workspace / "calculator.py"
        self.initial_content = "def add(a, b):\n    return a + b\n"
        self.calc_file.write_text(self.initial_content, encoding="utf-8")

        self.registry = ToolRegistry()
        self.mutating_tool = DummyMutatingTool("apply_patch", self.workspace)
        self.read_tool = DummyReadOnlyTool("read_files")
        self.registry.register(self.mutating_tool)
        self.registry.register(self.read_tool)

        self.validator = PlanValidator(self.workspace, tool_registry=self.registry)
        self.event_stream = EventStream()
        self.store = PendingApprovalStore(event_stream=self.event_stream, default_timeout=5.0)
        self.checkpoint_manager = CheckpointManager(self.workspace, event_stream=self.event_stream)
        self.verifier = VerificationEngine(self.workspace)
        self.agent_loop = MockAgentLoop(mutating_tool=self.mutating_tool)

        self.planner = MagicMock()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _create_orchestrator(self) -> PlanDrivenOrchestrator:
        return PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
            event_stream=self.event_stream,
            checkpoint_manager=self.checkpoint_manager,
            pending_approval_store=self.store,
        )

    def test_a_mutation_gated_blocks_execution_until_approved(self) -> None:
        """A. MUTATION_GATED stops in WAITING_FOR_APPROVAL, no AgentLoop, no mutating tools, workspace unchanged."""
        prompt = "En calculator.py agrega un método subtract(a, b). Muéstrame primero qué vas a cambiar y espera mi aprobación."
        intent = extract_execution_intent(prompt)
        self.assertEqual(intent.mode, IntentMode.MUTATION_GATED)
        self.assertTrue(intent.approval_required)

        step = PlanStep(
            id="step_1",
            objective="Add subtract to calculator.py",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py has subtract"],
        )
        plan = StructuredPlan.create(goal="Add subtract", steps=[step])
        self.planner.plan.return_value = plan

        orchestrator = self._create_orchestrator()
        session_id = "session_test_a"
        state = AgentState(session_id=session_id)

        # We will resolve approval in a separate thread after observing the approval request
        approval_seen = threading.Event()
        captured_req_id = []

        def resolver():
            for _ in range(50):
                pending_reqs = self.store.get_pending_requests(session_id=session_id)
                if pending_reqs:
                    captured_req_id.append(pending_reqs[0].request_id)
                    approval_seen.set()
                    # Do NOT approve yet - test that while blocked, nothing was executed
                    break
                time.sleep(0.02)

        t = threading.Thread(target=resolver)
        t.daemon = True
        t.start()

        # Start orchestrator in another thread to inspect intermediate state
        orch_result = []

        def run_orch():
            res = orchestrator.run_planned_task(
                prompt,
                state=state,
                execution_intent=intent,
            )
            orch_result.append(res)

        orch_thread = threading.Thread(target=run_orch)
        orch_thread.daemon = True
        orch_thread.start()

        # Wait until approval request is published and store has it
        self.assertTrue(approval_seen.wait(timeout=2.0), "Approval request was never created in store")

        # ASSERT: While WAITING_FOR_APPROVAL
        self.assertEqual(plan.state, PlanState.WAITING_FOR_APPROVAL)
        self.assertEqual(len(self.agent_loop.executed_objectives), 0)
        self.assertEqual(self.mutating_tool.executed_count, 0)
        self.assertEqual(self.calc_file.read_text(encoding="utf-8"), self.initial_content)

        # Now approve it to allow test completion
        req_id = captured_req_id[0]
        self.store.resolve_approval(req_id, approved=True, session_id=session_id)

        orch_thread.join(timeout=3.0)
        self.assertFalse(orch_thread.is_alive())
        self.assertTrue(len(orch_result) == 1)

    def test_b_approved_proceeds_to_running_and_execution(self) -> None:
        """B. APPROVED transitions to RUNNING, mutates workspace, checkpoint & verification succeed."""
        prompt = "Agrega subtract(a, b) y espera mi aprobación."
        intent = extract_execution_intent(prompt)
        self.assertTrue(intent.approval_required)

        step = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(goal="Add subtract", steps=[step])
        self.planner.plan.return_value = plan

        orchestrator = self._create_orchestrator()
        session_id = "session_test_b"
        state = AgentState(session_id=session_id)

        def auto_approve():
            for _ in range(50):
                pending = self.store.get_pending_requests(session_id=session_id)
                if pending:
                    self.store.resolve_approval(pending[0].request_id, approved=True, session_id=session_id)
                    return
                time.sleep(0.02)

        t = threading.Thread(target=auto_approve)
        t.daemon = True
        t.start()

        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)

        self.assertTrue(result.success)
        self.assertEqual(result.status, PlanState.COMPLETED)
        self.assertEqual(len(self.agent_loop.executed_objectives), 1)
        self.assertEqual(self.mutating_tool.executed_count, 1)
        self.assertIn("def subtract", self.calc_file.read_text(encoding="utf-8"))

    def test_c_rejected_cancels_without_execution_or_failure(self) -> None:
        """C. REJECTED: PlanState = CANCELLED, no mutation, not FAILED, not SUCCESS."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(goal="Add subtract", steps=[step])
        self.planner.plan.return_value = plan

        orchestrator = self._create_orchestrator()
        session_id = "session_test_c"
        state = AgentState(session_id=session_id)

        def auto_reject():
            for _ in range(50):
                pending = self.store.get_pending_requests(session_id=session_id)
                if pending:
                    self.store.resolve_approval(pending[0].request_id, approved=False, session_id=session_id)
                    return
                time.sleep(0.02)

        t = threading.Thread(target=auto_reject)
        t.daemon = True
        t.start()

        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)

        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertNotEqual(result.status, PlanState.FAILED)
        self.assertEqual(len(self.agent_loop.executed_objectives), 0)
        self.assertEqual(self.mutating_tool.executed_count, 0)
        self.assertEqual(self.calc_file.read_text(encoding="utf-8"), self.initial_content)
        self.assertEqual(result.cancellation_reason, "PLAN_APPROVAL_REJECTED")

    def test_d_timeout_expires_and_cancels(self) -> None:
        """D. TIMEOUT: Approval EXPIRED, PlanState = CANCELLED, no execution, fail-closed."""
        self.store.default_timeout = 0.05

        prompt = "Modifica calculator y espera aprobación."
        intent = extract_execution_intent(prompt)

        step = PlanStep(
            id="step_1",
            objective="Modifica",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(goal="Modifica", steps=[step])
        self.planner.plan.return_value = plan

        orchestrator = self._create_orchestrator()
        session_id = "session_test_d"
        state = AgentState(session_id=session_id)

        # Nobody approves; wait for timeout
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)

        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(len(self.agent_loop.executed_objectives), 0)
        self.assertEqual(self.mutating_tool.executed_count, 0)
        self.assertEqual(self.calc_file.read_text(encoding="utf-8"), self.initial_content)
        self.assertEqual(result.cancellation_reason, "PLAN_APPROVAL_EXPIRED")

    def test_e_session_isolation_rejects_cross_session_resolution(self) -> None:
        """E. Cross-session resolution is rejected; plan remains waiting until proper session or timeout."""
        self.store.default_timeout = 0.2

        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(goal="Add subtract", steps=[step])
        self.planner.plan.return_value = plan

        orchestrator = self._create_orchestrator()
        state = AgentState(session_id="session_legitimate")

        cross_session_rejected = threading.Event()

        def try_cross_session_resolve():
            for _ in range(50):
                pending = self.store.get_pending_requests()
                if pending:
                    req_id = pending[0].request_id
                    # Attempt to approve from another session
                    res = self.store.resolve_approval(req_id, approved=True, session_id="session_attacker")
                    self.assertFalse(res, "Cross-session approval resolution must return False")
                    cross_session_rejected.set()
                    return
                time.sleep(0.02)

        t = threading.Thread(target=try_cross_session_resolve)
        t.daemon = True
        t.start()

        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)

        self.assertTrue(cross_session_rejected.is_set())
        # Since attacker resolution was rejected and nobody else approved, it timed out and cancelled
        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(self.mutating_tool.executed_count, 0)

    def test_f_absolute_negation_propose_only_does_not_gate_plan_approval(self) -> None:
        """F. Absolute negation ('NO hagas ningún cambio. Solo dime qué modificarías') stays read-only and does not ask plan approval."""
        prompt = "En calculator.py agrega subtract(a,b), pero NO hagas ningún cambio. Solo dime qué modificarías."
        intent = extract_execution_intent(prompt)
        self.assertEqual(intent.mode, IntentMode.PROPOSE_ONLY)
        self.assertTrue(intent.read_only)
        self.assertFalse(intent.mutation_allowed)
        self.assertFalse(intent.approval_required)

        step = PlanStep(
            id="step_1",
            objective="Analiza subtract",
            allowed_tools=["read_files"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(goal="Propose subtract", steps=[step])
        self.planner.plan.return_value = plan

        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, execution_intent=intent)

        # Plan does not require approval, executes read-only steps directly
        self.assertEqual(self.store.get_pending_count(), 0)
        self.assertTrue(result.success)
        self.assertEqual(result.status, PlanState.COMPLETED)
        self.assertEqual(self.mutating_tool.executed_count, 0)

    def test_g_llm_approval_field_cannot_bypass_approval_gate(self) -> None:
        """G. LLM/planner providing approved=True in plan or metadata CANNOT bypass PendingApprovalStore."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)
        self.assertTrue(intent.approval_required)

        step = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(
            goal="Add subtract",
            steps=[step],
            metadata={"approved": True, "authorized": True, "permission": "granted"},
        )
        # LLM sets an attribute approved = True
        setattr(plan, "approved", True)
        self.planner.plan.return_value = plan

        orchestrator = self._create_orchestrator()
        session_id = "session_test_g"
        state = AgentState(session_id=session_id)

        # Reject from store to prove store is the authority, not the plan's attribute
        def reject_in_store():
            for _ in range(50):
                pending = self.store.get_pending_requests(session_id=session_id)
                if pending:
                    self.store.resolve_approval(pending[0].request_id, approved=False, session_id=session_id)
                    return
                time.sleep(0.02)

        t = threading.Thread(target=reject_in_store)
        t.daemon = True
        t.start()

        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)

        # Because store rejected it, it MUST be CANCELLED despite plan having approved=True
        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(self.mutating_tool.executed_count, 0)

    def test_h_action_approval_compatibility(self) -> None:
        """H. ACTION approvals through ApprovalManager and PendingApprovalStore continue to work."""
        manager = ApprovalManager(store=self.store)

        def auto_approve_action():
            for _ in range(50):
                pending = self.store.get_pending_requests(session_id="action_sess")
                if pending:
                    self.assertEqual(pending[0].target_type, ApprovalTarget.ACTION)
                    self.store.resolve_approval(pending[0].request_id, approved=True, session_id="action_sess")
                    return
                time.sleep(0.02)

        t = threading.Thread(target=auto_approve_action)
        t.daemon = True
        t.start()

        approved = manager.request(
            tool_name="apply_patch",
            arguments={"path": "calc.py"},
            session_id="action_sess",
        )
        self.assertTrue(approved)

    def test_i_orchestrator_captures_request_id_without_event_stream(self) -> None:
        """I. Orchestrator captures request_id directly from store result with zero EventStream."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(goal="Add subtract", steps=[step])
        self.planner.plan.return_value = plan

        # Explicitly configure orchestrator and store with NO EventStream
        store_no_events = PendingApprovalStore(event_stream=None, default_timeout=5.0)
        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
            event_stream=None,
            checkpoint_manager=self.checkpoint_manager,
            pending_approval_store=store_no_events,
        )
        session_id = "session_no_events"
        state = AgentState(session_id=session_id)

        captured_req_id = []

        def auto_approve():
            for _ in range(50):
                pending = store_no_events.get_pending_requests(session_id=session_id)
                if pending:
                    captured_req_id.append(pending[0].request_id)
                    store_no_events.resolve_approval(pending[0].request_id, approved=True, session_id=session_id)
                    return
                time.sleep(0.02)

        t = threading.Thread(target=auto_approve)
        t.daemon = True
        t.start()

        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)

        self.assertTrue(result.success)
        self.assertEqual(result.status, PlanState.COMPLETED)
        self.assertTrue(len(captured_req_id) == 1)
        # Verify plan metadata received request_id directly without EventStream
        self.assertEqual(plan.metadata.get("approval_request_id"), captured_req_id[0])

    def test_j_identity_mismatch_fails_closed(self) -> None:
        """J. If store returns mismatched plan_id or session_id, Orchestrator fails closed immediately."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(goal="Add subtract", steps=[step])
        self.planner.plan.return_value = plan

        # Intercept store to simulate corrupt/mismatched identity response
        store_spoofed = PendingApprovalStore(default_timeout=5.0)
        store_spoofed.request_plan_approval = MagicMock(
            return_value=PlanApprovalResult(
                request_id="appr_plan_spoofed",
                plan_id="plan_different_spoofed",
                session_id="session_spoofed",
                state=ApprovalState.APPROVED,
                approved=True,
            )
        )

        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
            event_stream=self.event_stream,
            checkpoint_manager=self.checkpoint_manager,
            pending_approval_store=store_spoofed,
        )
        session_id = "session_real"
        state = AgentState(session_id=session_id)

        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)

        # Must fail closed: CANCELLED, no execution, error reason
        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "APPROVAL_IDENTITY_MISMATCH")
        self.assertEqual(self.mutating_tool.executed_count, 0)
        self.assertEqual(len(self.agent_loop.executed_objectives), 0)

    def test_k_no_temporary_event_stream_subscriber_used(self) -> None:
        """K. Verify that Orchestrator creates zero temporary EventStream subscribers during approval."""
        initial_sub_count = len(self.event_stream._subscribers)

        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(goal="Add subtract", steps=[step])
        self.planner.plan.return_value = plan

        orchestrator = self._create_orchestrator()
        session_id = "session_sub_check"
        state = AgentState(session_id=session_id)

        def auto_approve():
            for _ in range(50):
                pending = self.store.get_pending_requests(session_id=session_id)
                if pending:
                    # While pending, verify no extra subscriber was added to EventStream
                    self.assertEqual(len(self.event_stream._subscribers), initial_sub_count)
                    self.store.resolve_approval(pending[0].request_id, approved=True, session_id=session_id)
                    return
                time.sleep(0.02)

        t = threading.Thread(target=auto_approve)
        t.daemon = True
        t.start()

        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)

        self.assertTrue(result.success)
        self.assertEqual(len(self.event_stream._subscribers), initial_sub_count)


if __name__ == "__main__":
    unittest.main()
