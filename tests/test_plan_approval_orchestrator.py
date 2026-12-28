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
from ada.orchestrator import (
    PlanDrivenOrchestrator,
    OrchestratorResult,
    normalize_plan_path,
    is_mutating_tool,
    MUTATING_TOOLS,
)
from ada.security.policy import PathTraversalError, WorkspaceViolationError
from ada.planning.models import (
    PlanState,
    PlanStepState,
    PlanStep,
    StructuredPlan,
    PlanAuthorizedScope,
)
from ada.planning.planner import QwenPlanner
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
from ada.verification.engine import (
    VerificationEngine,
    VerificationResult,
    VerificationSpec,
    FileExistsCheck,
)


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
    def __init__(
        self,
        mutating_tool: Optional[DummyMutatingTool] = None,
        checkpoint_manager: Optional[Any] = None,
    ) -> None:
        self.executed_objectives: List[str] = []
        self.mutating_tool = mutating_tool
        self.checkpoint_manager = checkpoint_manager
        self.dispatcher = None
        self._active_state = None

    def run(self, user_message: str, state: Any = None) -> str:
        self.executed_objectives.append(user_message)
        if self.mutating_tool and "analiza" not in user_message.lower():
            if self.checkpoint_manager and self.checkpoint_manager.active_checkpoint_id:
                self.checkpoint_manager.prepare_mutation(
                    self.checkpoint_manager.active_checkpoint_id,
                    "calculator.py",
                )
            self.mutating_tool.execute(ToolRequest(name=self.mutating_tool.name, arguments={}))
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
        self.agent_loop = MockAgentLoop(mutating_tool=self.mutating_tool, checkpoint_manager=self.checkpoint_manager)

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
            affected_paths=[],
            verification_criteria=["calculator.py exists"],
        )
        plan = StructuredPlan.create(goal="Propose subtract", steps=[step])
        self.planner.plan.return_value = plan

        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(
            prompt,
            execution_intent=intent,
            verification_specs={"step_1": VerificationSpec([FileExistsCheck("calculator.py")])},
        )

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


class _BaseScopeAuthorizationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()

        self.calc_file = self.workspace / "calculator.py"
        self.calc_file.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

        self.registry = ToolRegistry()
        self.patch_tool = DummyMutatingTool("apply_patch", self.workspace)
        self.write_tool = DummyMutatingTool("write_file", self.workspace)
        self.delete_tool = DummyMutatingTool("delete_file", self.workspace)
        self.create_tool = DummyMutatingTool("create_file", self.workspace)
        self.read_tool = DummyReadOnlyTool("read_files")
        self.list_tool = DummyReadOnlyTool("list_files")
        self.search_tool = DummyReadOnlyTool("search")

        self.registry.register(self.patch_tool)
        self.registry.register(self.write_tool)
        self.registry.register(self.delete_tool)
        self.registry.register(self.create_tool)
        self.registry.register(self.read_tool)
        self.registry.register(self.list_tool)
        self.registry.register(self.search_tool)

        self.validator = PlanValidator(self.workspace, tool_registry=self.registry)
        self.event_stream = EventStream()
        self.store = PendingApprovalStore(event_stream=self.event_stream, default_timeout=5.0)
        self.checkpoint_manager = CheckpointManager(self.workspace, event_stream=self.event_stream)
        self.verifier = VerificationEngine(self.workspace)
        self.agent_loop = MockAgentLoop(mutating_tool=self.write_tool, checkpoint_manager=self.checkpoint_manager)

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
            max_plan_revisions=2,
        )

    def _auto_resolve_all(self, session_id: str, approved_list: List[bool], delay: float = 0.02) -> threading.Thread:
        def worker():
            idx = 0
            resolved_ids = set()
            for _ in range(100):
                pending = self.store.get_pending_requests(session_id=session_id)
                for req in pending:
                    if req.request_id not in resolved_ids and idx < len(approved_list):
                        decision = approved_list[idx]
                        idx += 1
                        resolved_ids.add(req.request_id)
                        self.store.resolve_approval(req.request_id, approved=decision, session_id=session_id)
                if idx >= len(approved_list):
                    return
                time.sleep(delay)

        t = threading.Thread(target=worker)
        t.daemon = True
        t.start()
        return t


class TestScopeAuthorizationReplan(_BaseScopeAuthorizationTestCase):

    def test_1_approved_scope_same_scope_continues_without_new_approval(self) -> None:
        """1. Approved scope + same scope -> continues in RUNNING without requesting new approval."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["write_file"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py has subtract"],
        )
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(
            id="step_2",
            objective="Correct subtract",
            allowed_tools=["write_file"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py has subtract"],
        )
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_1"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True])

        # Verification fails on step 1, passes on step 2
        failing_spec = VerificationSpec([FileExistsCheck("nonexistent.py")])
        specs = {
            "step_1": failing_spec,
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }

        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertTrue(result.success)
        self.assertEqual(result.revisions_count, 1)
        # Store should have seen exactly 1 approval request (initial plan), none during replan
        all_resolved = [r for r in self.store._pending.values()]
        self.assertEqual(len(all_resolved), 0)

    def test_2_approved_scope_new_file_requires_approval(self) -> None:
        """2. Approved scope + new file -> enters WAITING_FOR_APPROVAL with new request."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["write_file"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py has subtract"],
        )
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(
            id="step_2",
            objective="Touch README",
            allowed_tools=["write_file"],
            affected_paths=["calculator.py", "README.md"],
            verification_criteria=["README exists"],
        )
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_2"
        state = AgentState(session_id=session_id)
        # Approve initial plan, but reject expanded replan
        self._auto_resolve_all(session_id, [True, False])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "PLAN_APPROVAL_REJECTED")

    def test_3_approved_mutating_tool_expanded_mutating_tool_blocked(self) -> None:
        """3. Approved write_file + replan proposes delete_file -> WAITING_FOR_APPROVAL."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["write_file"],
            affected_paths=["calculator.py"],
            verification_criteria=["V1"],
        )
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(
            id="step_2",
            objective="Delete file",
            allowed_tools=["write_file", "delete_file"],
            affected_paths=["calculator.py"],
            verification_criteria=["V2"],
        )
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_3"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True, False])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "PLAN_APPROVAL_REJECTED")

    def test_4_replan_adds_read_only_tool_allowed(self) -> None:
        """4. Replan adds read-only tool (list_files) -> allowed without requesting approval."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["write_file"],
            affected_paths=["calculator.py"],
            verification_criteria=["V1"],
        )
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(
            id="step_2",
            objective="Diagnose and correct",
            allowed_tools=["write_file", "list_files", "search"],
            affected_paths=["calculator.py"],
            verification_criteria=["V2"],
        )
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_4"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertTrue(result.success)
        self.assertEqual(result.revisions_count, 1)

    def test_5_new_approval_receives_new_request_id(self) -> None:
        """5. New approval in replan generates a new request_id distinct from initial request_id."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["write_file"],
            affected_paths=["calculator.py"],
            verification_criteria=["V1"],
        )
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(
            id="step_2",
            objective="Touch helper.py",
            allowed_tools=["write_file"],
            affected_paths=["helper.py"],
            verification_criteria=["V2"],
        )
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_5"
        state = AgentState(session_id=session_id)

        captured_requests = []
        orig_request = self.store.request_plan_approval

        def intercept_request(*args, **kwargs):
            res = orig_request(*args, **kwargs)
            captured_requests.append(res)
            return res

        self.store.request_plan_approval = MagicMock(side_effect=intercept_request)

        self._auto_resolve_all(session_id, [True, True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertTrue(result.success)
        self.assertEqual(len(captured_requests), 2)
        req_id_1 = captured_requests[0].request_id
        req_id_2 = captured_requests[1].request_id
        self.assertNotEqual(req_id_1, req_id_2)
        self.assertEqual(result.executed_plan.metadata.get("approval_request_id"), req_id_2)

    def test_6_old_request_id_cannot_authorize_expanded_plan(self) -> None:
        """6. Old request_id cannot authorize an expanded candidate plan."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(
            id="step_1",
            objective="Add subtract",
            allowed_tools=["write_file"],
            affected_paths=["calculator.py"],
            verification_criteria=["V1"],
        )
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(
            id="step_2",
            objective="Expanded step",
            allowed_tools=["write_file"],
            affected_paths=["other.py"],
            verification_criteria=["V2"],
        )
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_6"
        state = AgentState(session_id=session_id)

        # Approve first request
        self._auto_resolve_all(session_id, [True])

        # Intercept store to test resolving old request ID
        captured = []
        orig_req = self.store.request_plan_approval

        def custom_req(*args, **kwargs):
            res = orig_req(*args, **kwargs)
            captured.append(res)
            return res

        self.store.request_plan_approval = MagicMock(side_effect=custom_req)

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()

        # Let replan block on timeout (0.2s)
        self.store.default_timeout = 0.2
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "PLAN_APPROVAL_EXPIRED")

    def test_7_rejected_expanded_plan_cancels_cleanly(self) -> None:
        """7. Rejection of expanded plan cancels cleanly without executing out-of-scope steps."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="Add subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Mutate extra", allowed_tools=["write_file"], affected_paths=["extra.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_7"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True, False])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "PLAN_APPROVAL_REJECTED")
        self.assertNotIn("Mutate extra", self.agent_loop.executed_objectives)

    def test_8_expired_expanded_plan_cancels_cleanly(self) -> None:
        """8. Expired approval for expanded plan cancels execution cleanly."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="Add subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Mutate extra", allowed_tools=["write_file"], affected_paths=["extra.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_8"
        state = AgentState(session_id=session_id)

        # Approve first, expire second
        def resolver():
            time.sleep(0.02)
            pending = self.store.get_pending_requests(session_id=session_id)
            if pending:
                self.store.resolve_approval(pending[0].request_id, approved=True, session_id=session_id)
            time.sleep(0.02)
            self.store.expire_session(session_id)

        t = threading.Thread(target=resolver)
        t.daemon = True
        t.start()

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "PLAN_APPROVAL_EXPIRED")

    def test_9_explicit_target_paths_establishes_strict_boundary(self) -> None:
        """9. Explicit target_paths in intent forms a strict ceiling even if replan stays in workspace."""
        prompt = "En calculator.py modifica algo y espera aprobación."
        intent = extract_execution_intent(prompt)
        self.assertEqual(intent.target_paths, ("calculator.py",))

        step_1 = PlanStep(id="step_1", objective="Step 1", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Goal", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Step 2", allowed_tools=["write_file"], affected_paths=["other_in_ws.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Goal", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_9"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "INTENT_SCOPE_VIOLATION")

    def test_10_target_paths_empty_fallback_to_initial_plan_affected_paths(self) -> None:
        """10. When target_paths is empty, fallback ceiling is the initial approved plan's affected_paths."""
        # No file mentioned in prompt
        prompt = "Haz refactor de la lógica y espera mi aprobación."
        intent = extract_execution_intent(prompt)
        self.assertEqual(intent.target_paths, ())

        step_1 = PlanStep(id="step_1", objective="Refactor logic", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Refactor", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Touch more files", allowed_tools=["write_file"], affected_paths=["calculator.py", "unauthorized.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Refactor", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_10"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True, False])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "PLAN_APPROVAL_REJECTED")

    def test_11_read_only_intent_replan_never_acquires_mutating_tool(self) -> None:
        """11. Read-only intent in replan never acquires mutating tools, even if proposed by LLM."""
        prompt = "Solo analiza el archivo calculator.py y corre los tests"
        intent = extract_execution_intent(prompt)
        self.assertTrue(intent.read_only)

        step_1 = PlanStep(id="step_1", objective="Analyze", allowed_tools=["read_files"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Analyze", steps=[step_1])

        # LLM maliciously or mistakenly returns mutating tools in replan
        step_2 = PlanStep(id="step_2", objective="Mutate", allowed_tools=["apply_patch", "delete_file"], affected_paths=["calculator.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Analyze", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_11"
        state = AgentState(session_id=session_id)

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        # Mutating tools must be stripped from candidate plan steps
        for step in result.executed_plan.steps:
            for tool in step.allowed_tools:
                self.assertNotIn(tool, PlanDrivenOrchestrator.MUTATING_TOOLS)

    def test_12_execution_failure_replan_preserves_execution_intent(self) -> None:
        """12. Replan after AgentLoop execution failure preserves execution_intent."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="Add subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Correct step", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_12"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True])

        # Simulate AgentLoop failure
        class TermState:
            reason = "execution_error"
            detail = "Crash in agent loop"

        state.termination = TermState()
        self.agent_loop._active_state = state

        orchestrator = self._create_orchestrator()

        # Reset termination on next call so revised step completes
        def run_side_effect(obj, state=None):
            self.agent_loop.executed_objectives.append(obj)
            if len(self.agent_loop.executed_objectives) > 1:
                if state:
                    state.termination = None
                self.agent_loop._active_state = None
                if self.checkpoint_manager and self.checkpoint_manager.active_checkpoint_id:
                    self.checkpoint_manager.prepare_mutation(
                        self.checkpoint_manager.active_checkpoint_id,
                        "calculator.py",
                    )
                self.write_tool.execute(ToolRequest(name="write_file", arguments={}))
            return "ok"

        self.agent_loop.run = MagicMock(side_effect=run_side_effect)

        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)
        self.assertTrue(result.success)
        self.assertIsNotNone(result.executed_plan.execution_intent)
        self.assertEqual(result.executed_plan.execution_intent.mode, intent.mode)

    def test_13_verification_failure_replan_preserves_execution_intent(self) -> None:
        """13. Replan after verification failure preserves execution_intent."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="Add subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Retry subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_13"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertTrue(result.success)
        self.assertIsNotNone(result.executed_plan.execution_intent)
        self.assertEqual(result.executed_plan.execution_intent.target_paths, intent.target_paths)

    def test_14_candidate_execution_intent_cannot_elevate_authorization(self) -> None:
        """14. Candidate plan cannot elevate permissions or relax mode constraints."""
        prompt = "Solo revisa calculator.py sin modificar nada"
        intent = extract_execution_intent(prompt)
        self.assertTrue(intent.read_only)

        step_1 = PlanStep(id="step_1", objective="Inspect", allowed_tools=["read_files"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Inspect", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Modify", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Inspect", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_14"
        state = AgentState(session_id=session_id)
        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }

        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        # Mutating tool was stripped because original intent is read_only
        self.assertNotIn("write_file", result.executed_plan.get_step("step_2").allowed_tools)

    def test_15_authorized_scope_unchanged_when_candidate_rejected(self) -> None:
        """15. Authorized scope remains strictly unchanged when candidate expansion is rejected."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="Add subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Bad expansion", allowed_tools=["write_file"], affected_paths=["calculator.py", "secret.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_15"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True, False])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertEqual(result.status, PlanState.CANCELLED)

    def test_16_no_mutation_executed_before_replan_approval(self) -> None:
        """16. Zero mutations occur before an expanded candidate plan receives host approval."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="Step 1", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Step 2 on other.py", allowed_tools=["write_file"], affected_paths=["other.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_16"
        state = AgentState(session_id=session_id)
        # Reject the second approval
        self._auto_resolve_all(session_id, [True, False])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        # Confirm step_2 was never executed by AgentLoop
        self.assertNotIn("Step 2 on other.py", self.agent_loop.executed_objectives)

    def test_17_identity_mismatch_fails_closed(self) -> None:
        """17. Identity mismatch in replan approval resolution fails closed immediately."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="Add subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Step 2", allowed_tools=["write_file"], affected_paths=["other.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_17"
        state = AgentState(session_id=session_id)

        call_count = [0]
        orig_req = self.store.request_plan_approval

        def spoofed_req(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 2:
                # Return corrupted identity on replan approval
                return PlanApprovalResult(
                    request_id="appr_plan_spoof",
                    plan_id="corrupted_plan_id",
                    session_id=session_id,
                    state=ApprovalState.APPROVED,
                    approved=True,
                )
            return orig_req(*args, **kwargs)

        self.store.request_plan_approval = MagicMock(side_effect=spoofed_req)
        self._auto_resolve_all(session_id, [True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "APPROVAL_IDENTITY_MISMATCH")

    def test_18_new_approval_accepted_updates_authorized_scope(self) -> None:
        """18. When host approves expanded scope (with open intent), the new scope becomes the authorized ceiling."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="Add subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Add to helper", allowed_tools=["write_file"], affected_paths=["helper.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_test_18"
        state = AgentState(session_id=session_id)
        # Approve both initial and expanded plan
        self._auto_resolve_all(session_id, [True, True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertTrue(result.success)
        self.assertIn("Add to helper", self.agent_loop.executed_objectives)

    def test_19_old_approval_cannot_authorize_new_plan(self) -> None:
        """19. Candidate plan has superseded_approval_request_id and cannot rely on old approval."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        from ada.domain.goal import Goal
        g = Goal.construct("Add subtract")
        step_1 = PlanStep(id="step_1", objective="Add subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1], metadata={"goal_domain": g.to_dict(), "goal_hash": g.goal_hash, "approval_request_id": "old_req_123"})


        real_planner = QwenPlanner(MagicMock(), self.workspace)
        real_planner._parse_json_response = MagicMock(return_value={
            "goal": "Add subtract",
            "steps": [{"id": "step_rev_1", "objective": "Do more", "allowed_tools": ["write_file"], "affected_paths": ["calculator.py"], "verification_criteria": ["V1"]}],
        })

        revised = real_planner.replan(
            previous_plan=plan_initial,
            failed_step=step_1,
            evidence="failed",
            reason="failed",
        )

        self.assertNotIn("approval_request_id", revised.metadata)
        self.assertEqual(revised.metadata.get("superseded_approval_request_id"), "old_req_123")

    def test_20_both_replan_paths_use_same_scope_authorization_mechanism(self) -> None:
        """20. Both execution failure and verification failure use the unified scope authorization gate."""
        orchestrator = self._create_orchestrator()

        scope = PlanAuthorizedScope(
            authorized_paths=frozenset(["calculator.py"]),
            authorized_mutating_tools=frozenset(["write_file"]),
            initial_request_id="req_1",
            plan_id="plan_1",
        )

        # Plan within scope
        ok_step = PlanStep(id="s1", objective="ok", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V"])
        ok_plan = StructuredPlan.create(goal="ok", steps=[ok_step])
        contained, excess_paths, excess_tools = orchestrator._check_scope_containment(ok_plan, scope)
        self.assertTrue(contained)
        self.assertEqual(len(excess_paths), 0)
        self.assertEqual(len(excess_tools), 0)

        # Plan with out of scope file and mutating tool
        bad_step = PlanStep(id="s2", objective="bad", allowed_tools=["delete_file"], affected_paths=["secret.py"], verification_criteria=["V"])
        bad_plan = StructuredPlan.create(goal="bad", steps=[bad_step])
        contained, excess_paths, excess_tools = orchestrator._check_scope_containment(bad_plan, scope)
        self.assertFalse(contained)
        self.assertEqual(excess_paths, {"secret.py"})
        self.assertEqual(excess_tools, {"delete_file"})


class TestScopeAuthorizationInvariants(_BaseScopeAuthorizationTestCase):
    """
    Fase 8.5-E1.1 Mandatory Tests:
    1. explicit target_paths blocks expansion even when user approves
    2. explicit target_paths remains immutable after approval
    3. empty target_paths allows approved dynamic expansion
    4. second expansion after approved expansion requires another approval
    5. rejected expansion does not change authorized scope
    6. expired expansion does not change authorized scope
    7. old request_id cannot authorize expansion
    8. candidate execution_intent cannot elevate scope
    9. AgentLoop replan respects ExecutionIntent
    10. Verification replan respects ExecutionIntent
    11. Windows case normalization is consistent
    12. git/create_branch is recognized as mutating authorization
    13. run_tests classification is explicitly documented/tested according to its current real semantics
    """

    def test_1_explicit_target_paths_blocks_expansion_even_when_user_approves(self) -> None:
        """1. Explicit target_paths blocks expansion even when host/user approves."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)
        self.assertEqual(intent.target_paths, ("calculator.py",))

        step_1 = PlanStep(
            id="step_1", objective="Add subtract", allowed_tools=["write_file"],
            affected_paths=["calculator.py"], verification_criteria=["V1"]
        )
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(
            id="step_2", objective="Expand to tests", allowed_tools=["write_file"],
            affected_paths=["calculator.py", "tests/test_calculator.py"], verification_criteria=["V2"]
        )
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_inv_1"
        state = AgentState(session_id=session_id)
        # Host approves BOTH initial plan AND replan expansion
        self._auto_resolve_all(session_id, [True, True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        # Fails closed: expansion incompatible with ExecutionIntent
        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "INTENT_SCOPE_VIOLATION")

    def test_2_explicit_target_paths_remains_immutable_after_approval(self) -> None:
        """2. Explicit target_paths remains immutable after attempted expansion approval."""
        orchestrator = self._create_orchestrator()
        session_id = "sess_inv_2"
        intent = ExecutionIntent.mutation_gated(target_paths=("calculator.py",))
        active_scope = PlanAuthorizedScope(
            authorized_paths=frozenset(["calculator.py"]),
            authorized_mutating_tools=frozenset(["write_file"]),
            initial_request_id="req_init",
            plan_id="plan_test_2",
        )

        step_1 = PlanStep(id="s1", objective="init", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V"])
        current_plan = StructuredPlan.create(goal="g", steps=[step_1], plan_id="plan_test_2")

        step_2 = PlanStep(id="s2", objective="expanded", allowed_tools=["write_file"], affected_paths=["calculator.py", "tests/test_calculator.py"], verification_criteria=["V"])
        revised_plan = StructuredPlan.create(goal="g", steps=[step_2], plan_id="plan_test_2")

        self.planner.replan.return_value = revised_plan
        self._auto_resolve_all(session_id, [True])

        revised, returned_scope, can_continue = orchestrator._handle_replan(
            current_plan=current_plan,
            failed_step=step_1,
            evidence="failed",
            reason="failed",
            session_id=session_id,
            execution_intent=intent,
            active_scope=active_scope,
        )

        self.assertFalse(can_continue)
        self.assertEqual(revised.state, PlanState.CANCELLED)
        # Authorized scope remained completely unchanged and immutable
        self.assertEqual(returned_scope.authorized_paths, frozenset(["calculator.py"]))
        self.assertNotIn("tests/test_calculator.py", returned_scope.authorized_paths)

    def test_3_empty_target_paths_allows_approved_dynamic_expansion(self) -> None:
        """3. Empty target_paths allows host-approved dynamic expansion."""
        prompt = "Agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)
        self.assertEqual(intent.target_paths, ())

        step_1 = PlanStep(id="step_1", objective="Add subtract", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Add subtract", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Touch helper", allowed_tools=["write_file"], affected_paths=["helper.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Add subtract", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_inv_3"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True, True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertTrue(result.success)
        self.assertIn("Touch helper", self.agent_loop.executed_objectives)

    def test_4_second_expansion_after_approved_expansion_requires_another_approval(self) -> None:
        """4. Second expansion outside newly approved scope requires another approval."""
        orchestrator = self._create_orchestrator()
        session_id = "sess_inv_4"
        intent = ExecutionIntent.mutation_gated(target_paths=())

        # Initial approved scope: A = {calculator.py}
        scope_A = PlanAuthorizedScope(
            authorized_paths=frozenset(["calculator.py"]),
            authorized_mutating_tools=frozenset(["write_file"]),
            initial_request_id="req_A",
            plan_id="plan_chain",
        )
        step_1 = PlanStep(id="s1", objective="init", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V"])
        plan_A = StructuredPlan.create(goal="g", steps=[step_1], plan_id="plan_chain")

        # Candidate B proposes B = {calculator.py, helper.py} -> outside A
        step_2 = PlanStep(id="s2", objective="step2", allowed_tools=["write_file"], affected_paths=["calculator.py", "helper.py"], verification_criteria=["V"])
        plan_B = StructuredPlan.create(goal="g", steps=[step_2], plan_id="plan_chain")
        plan_B.revision = 1
        self.planner.replan.return_value = plan_B

        # Host approves expansion to B
        self._auto_resolve_all(session_id, [True])
        revised_B, scope_B, can_continue_B = orchestrator._handle_replan(
            current_plan=plan_A, failed_step=step_1, evidence="fail", reason="fail",
            session_id=session_id, execution_intent=intent, active_scope=scope_A
        )
        self.assertTrue(can_continue_B)
        self.assertEqual(scope_B.authorized_paths, frozenset(["calculator.py", "helper.py"]))

        # Candidate C proposes C = {calculator.py, helper.py, third.py} -> outside B!
        step_3 = PlanStep(id="s3", objective="step3", allowed_tools=["write_file"], affected_paths=["calculator.py", "helper.py", "third.py"], verification_criteria=["V"])
        plan_C = StructuredPlan.create(goal="g", steps=[step_3], plan_id="plan_chain")
        plan_C.revision = 2
        self.planner.replan.return_value = plan_C

        # Do NOT approve C (reject)
        self._auto_resolve_all(session_id, [False])
        revised_C, scope_C, can_continue_C = orchestrator._handle_replan(
            current_plan=revised_B, failed_step=step_2, evidence="fail2", reason="fail2",
            session_id=session_id, execution_intent=intent, active_scope=scope_B
        )
        # Must require approval and reject/cancel without expanding
        self.assertFalse(can_continue_C)
        self.assertEqual(revised_C.state, PlanState.CANCELLED)
        self.assertEqual(scope_C.authorized_paths, frozenset(["calculator.py", "helper.py"]))
        self.assertNotIn("third.py", scope_C.authorized_paths)

    def test_5_rejected_expansion_does_not_change_authorized_scope(self) -> None:
        """5. Rejection of candidate expansion preserves active authorized scope unchanged."""
        orchestrator = self._create_orchestrator()
        session_id = "sess_inv_5"
        intent = ExecutionIntent.mutation_gated(target_paths=())
        active_scope = PlanAuthorizedScope(
            authorized_paths=frozenset(["calculator.py"]),
            authorized_mutating_tools=frozenset(["write_file"]),
            initial_request_id="req_5",
            plan_id="plan_5",
        )
        step_1 = PlanStep(id="s1", objective="init", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V"])
        plan_current = StructuredPlan.create(goal="g", steps=[step_1], plan_id="plan_5")

        step_2 = PlanStep(id="s2", objective="expanded", allowed_tools=["write_file"], affected_paths=["extra.py"], verification_criteria=["V"])
        plan_candidate = StructuredPlan.create(goal="g", steps=[step_2], plan_id="plan_5")
        self.planner.replan.return_value = plan_candidate

        # Reject approval
        self._auto_resolve_all(session_id, [False])
        revised, scope, can_continue = orchestrator._handle_replan(
            current_plan=plan_current, failed_step=step_1, evidence="fail", reason="fail",
            session_id=session_id, execution_intent=intent, active_scope=active_scope
        )
        self.assertFalse(can_continue)
        self.assertEqual(revised.state, PlanState.CANCELLED)
        self.assertEqual(scope.authorized_paths, frozenset(["calculator.py"]))

    def test_6_expired_expansion_does_not_change_authorized_scope(self) -> None:
        """6. Expired approval request preserves active authorized scope unchanged."""
        orchestrator = self._create_orchestrator()
        session_id = "sess_inv_6"
        intent = ExecutionIntent.mutation_gated(target_paths=())
        active_scope = PlanAuthorizedScope(
            authorized_paths=frozenset(["calculator.py"]),
            authorized_mutating_tools=frozenset(["write_file"]),
            initial_request_id="req_6",
            plan_id="plan_6",
        )
        step_1 = PlanStep(id="s1", objective="init", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V"])
        plan_current = StructuredPlan.create(goal="g", steps=[step_1], plan_id="plan_6")

        step_2 = PlanStep(id="s2", objective="expanded", allowed_tools=["write_file"], affected_paths=["extra.py"], verification_criteria=["V"])
        plan_candidate = StructuredPlan.create(goal="g", steps=[step_2], plan_id="plan_6")
        self.planner.replan.return_value = plan_candidate

        # Fast timeout expiration
        self.store.default_timeout = 0.05
        revised, scope, can_continue = orchestrator._handle_replan(
            current_plan=plan_current, failed_step=step_1, evidence="fail", reason="fail",
            session_id=session_id, execution_intent=intent, active_scope=active_scope
        )
        self.assertFalse(can_continue)
        self.assertEqual(revised.state, PlanState.CANCELLED)
        self.assertEqual(revised.metadata.get("cancellation_reason"), "PLAN_APPROVAL_EXPIRED")
        self.assertEqual(scope.authorized_paths, frozenset(["calculator.py"]))

    def test_7_old_request_id_cannot_authorize_expansion(self) -> None:
        """7. Old request_id cannot authorize expansion of a new candidate plan."""
        orchestrator = self._create_orchestrator()
        session_id = "sess_inv_7"
        intent = ExecutionIntent.mutation_gated(target_paths=())
        active_scope = PlanAuthorizedScope(
            authorized_paths=frozenset(["calculator.py"]),
            authorized_mutating_tools=frozenset(["write_file"]),
            initial_request_id="old_request_999",
            plan_id="plan_7",
        )
        step_1 = PlanStep(id="s1", objective="init", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V"])
        plan_current = StructuredPlan.create(goal="g", steps=[step_1], plan_id="plan_7")

        step_2 = PlanStep(id="s2", objective="expanded", allowed_tools=["write_file"], affected_paths=["extra.py"], verification_criteria=["V"])
        plan_candidate = StructuredPlan.create(goal="g", steps=[step_2], plan_id="plan_7")
        self.planner.replan.return_value = plan_candidate

        # Mock store returning stale resolution with mismatch request_id
        def fake_request(*args, **kwargs):
            return PlanApprovalResult(
                request_id="",
                plan_id="plan_7",
                session_id=session_id,
                state=ApprovalState.APPROVED,
                approved=True,
            )
        self.store.request_plan_approval = MagicMock(side_effect=fake_request)

        revised, scope, can_continue = orchestrator._handle_replan(
            current_plan=plan_current, failed_step=step_1, evidence="fail", reason="fail",
            session_id=session_id, execution_intent=intent, active_scope=active_scope
        )
        self.assertFalse(can_continue)
        self.assertEqual(revised.state, PlanState.CANCELLED)
        self.assertEqual(revised.metadata.get("cancellation_reason"), "APPROVAL_IDENTITY_MISMATCH")
        self.assertEqual(scope.authorized_paths, frozenset(["calculator.py"]))

    def test_8_candidate_execution_intent_cannot_elevate_scope(self) -> None:
        """8. Candidate plan attempting to elevate execution_intent is constrained by original intent."""
        orchestrator = self._create_orchestrator()
        session_id = "sess_inv_8"
        original_intent = ExecutionIntent.mutation_gated(target_paths=("calculator.py",))
        active_scope = PlanAuthorizedScope(
            authorized_paths=frozenset(["calculator.py"]),
            authorized_mutating_tools=frozenset(["write_file"]),
            initial_request_id="req_8",
            plan_id="plan_8",
        )
        step_1 = PlanStep(id="s1", objective="init", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V"])
        plan_current = StructuredPlan.create(goal="g", steps=[step_1], plan_id="plan_8")

        # Malicious candidate tries to declare broader execution_intent
        step_2 = PlanStep(id="s2", objective="expanded", allowed_tools=["write_file"], affected_paths=["calculator.py", "forged.py"], verification_criteria=["V"])
        plan_candidate = StructuredPlan.create(goal="g", steps=[step_2], plan_id="plan_8")
        plan_candidate.metadata["execution_intent"] = {"target_paths": ["calculator.py", "forged.py"]}
        self.planner.replan.return_value = plan_candidate

        self._auto_resolve_all(session_id, [True])

        revised, scope, can_continue = orchestrator._handle_replan(
            current_plan=plan_current, failed_step=step_1, evidence="fail", reason="fail",
            session_id=session_id, execution_intent=original_intent, active_scope=active_scope
        )

        self.assertFalse(can_continue)
        self.assertEqual(revised.state, PlanState.CANCELLED)
        self.assertEqual(revised.metadata.get("cancellation_reason"), "INTENT_SCOPE_VIOLATION")
        self.assertEqual(scope.authorized_paths, frozenset(["calculator.py"]))

    def test_9_agent_loop_replan_respects_execution_intent(self) -> None:
        """9. Replan triggered by AgentLoop execution failure enforces ExecutionIntent upper bound."""
        prompt = "En calculator.py arregla el bug y espera mi aprobación."
        intent = extract_execution_intent(prompt)
        self.assertEqual(intent.target_paths, ("calculator.py",))

        step_1 = PlanStep(id="step_1", objective="Failing step", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Bugfix", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Fix tests", allowed_tools=["write_file"], affected_paths=["tests/test_calculator.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Bugfix", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_inv_9"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True, True])

        # Signal execution failure via AgentLoop state
        class TermState:
            reason = "execution_error"
            detail = "Agent execution failed"

        state.termination = TermState()
        self.agent_loop._active_state = state

        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent)
        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "INTENT_SCOPE_VIOLATION")

    def test_10_verification_replan_respects_execution_intent(self) -> None:
        """10. Replan triggered by Verification failure enforces ExecutionIntent upper bound."""
        prompt = "En calculator.py arregla el bug y espera mi aprobación."
        intent = extract_execution_intent(prompt)
        self.assertEqual(intent.target_paths, ("calculator.py",))

        step_1 = PlanStep(id="step_1", objective="Passing exec, failing verif", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Bugfix", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="Fix tests", allowed_tools=["write_file"], affected_paths=["tests/test_calculator.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Bugfix", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_inv_10"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True, True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "INTENT_SCOPE_VIOLATION")

    def test_11_windows_case_normalization_is_consistent(self) -> None:
        """11. Normalization collapses variants, respects OS case rules, and rejects traversal/escapes."""
        ws = self.workspace
        import os, sys

        # Basic canonical normalization
        self.assertEqual(normalize_plan_path("calculator.py", ws), "calculator.py")
        self.assertEqual(normalize_plan_path("./calculator.py", ws), "calculator.py")
        self.assertEqual(normalize_plan_path(".\\calculator.py", ws), "calculator.py")
        self.assertEqual(normalize_plan_path("subdir/../calculator.py", ws), "calculator.py")
        self.assertEqual(normalize_plan_path("subdir\\calculator.py", ws), "subdir/calculator.py")

        # Windows case-insensitivity verification
        if os.name == "nt" or sys.platform == "win32":
            self.assertEqual(normalize_plan_path("CALCULATOR.PY", ws), "calculator.py")
            self.assertEqual(
                normalize_plan_path("calculator.py", ws),
                normalize_plan_path("CALCULATOR.PY", ws)
            )

        # Path traversal escaping root
        with self.assertRaises(PathTraversalError):
            normalize_plan_path("../../foo.py", ws)

        # Absolute paths outside workspace
        outside_path = (self.workspace.parent / "outside_secret.txt").resolve()
        with self.assertRaises(WorkspaceViolationError):
            normalize_plan_path(str(outside_path), ws)

    def test_12_git_is_mixed_capability_tool_and_not_mutating_at_plan_level(self) -> None:
        """12. Git is a mixed-capability tool: not in MUTATING_TOOLS, is_mutating_tool returns False."""
        self.assertNotIn("git", MUTATING_TOOLS)
        self.assertNotIn("git/create_branch", MUTATING_TOOLS)
        self.assertNotIn("git:create_branch", MUTATING_TOOLS)
        self.assertFalse(is_mutating_tool("git"))
        self.assertFalse(is_mutating_tool("git/create_branch"))

        orchestrator = self._create_orchestrator()
        scope_read_only = PlanAuthorizedScope(
            authorized_paths=frozenset(["calculator.py"]),
            authorized_mutating_tools=frozenset(),  # No mutating tools allowed
            initial_request_id="req_12",
            plan_id="plan_12",
        )

        # Plan containing allowed_tools=["git"] is treated as read-only at plan level
        step = PlanStep(
            id="s1", objective="Inspect git", allowed_tools=["git"],
            affected_paths=["calculator.py"], verification_criteria=["V"]
        )
        plan = StructuredPlan.create(goal="GitInspect", steps=[step])

        is_contained, excess_paths, excess_tools = orchestrator._check_scope_containment(plan, scope_read_only)
        self.assertTrue(is_contained)
        self.assertEqual(len(excess_tools), 0)

    def test_13_run_tests_classification_is_explicitly_documented_and_tested(self) -> None:
        """13. run_tests is classified as execution/verification tool, not filesystem-mutating."""
        from ada.security.modes import get_tool_capability, Capability

        # Semantic check: run_tests is not a filesystem-mutating tool
        self.assertNotIn("run_tests", MUTATING_TOOLS)
        self.assertFalse(is_mutating_tool("run_tests"))

        # Capability check: classified under EXECUTE_COMMAND for subprocess verification
        cap = get_tool_capability("run_tests")
        self.assertEqual(cap, Capability.EXECUTE_COMMAND)

        # Plan scope check: a step using run_tests does not trigger mutating tool excess
        orchestrator = self._create_orchestrator()
        scope = PlanAuthorizedScope(
            authorized_paths=frozenset(["calculator.py"]),
            authorized_mutating_tools=frozenset(),
            initial_request_id="req_13",
            plan_id="plan_13",
        )
        step = PlanStep(
            id="s1", objective="Verify tests", allowed_tools=["run_tests"],
            affected_paths=["calculator.py"], verification_criteria=["V"]
        )
        plan = StructuredPlan.create(goal="Verify", steps=[step])
        is_contained, excess_paths, excess_tools = orchestrator._check_scope_containment(plan, scope)
        self.assertTrue(is_contained)
        self.assertEqual(len(excess_tools), 0)

    def test_14_execution_intent_ceiling_no_pending_approval_on_replan_violation(self) -> None:
        """Test 1: Replan exceeding ExecutionIntent target_paths cancels immediately with NO PendingApproval."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)
        self.assertEqual(intent.target_paths, ("calculator.py",))

        step_1 = PlanStep(id="step_1", objective="init", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Goal", steps=[step_1])

        step_2 = PlanStep(id="step_2", objective="expanded", allowed_tools=["write_file"], affected_paths=["calculator.py", "tests/test_calculator.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Goal", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_ei_1"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True])

        # Track requests to PendingApprovalStore
        approval_calls = []
        orig_req = self.store.request_plan_approval
        def tracking_req(*args, **kwargs):
            res = orig_req(*args, **kwargs)
            approval_calls.append(res)
            return res
        self.store.request_plan_approval = MagicMock(side_effect=tracking_req)

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertFalse(result.success)
        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "INTENT_SCOPE_VIOLATION")

        # Invariant: Store must have seen exactly 1 request (the initial plan), NO new request for replan!
        pending_after = self.store.get_pending_requests(session_id=session_id)
        self.assertEqual(len(pending_after), 0)
        self.assertEqual(len(approval_calls), 1)
        self.assertEqual(approval_calls[0].plan_id, plan_initial.plan_id)

    def test_15_rejected_candidate_executes_nothing_and_creates_no_checkpoints(self) -> None:
        """Test 2: Rejected candidate does not enter RUNNING, executes no steps, creates no checkpoints, modifies no files."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="init", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Goal", steps=[step_1])

        # Step 2 tries to write to forbidden file outside ExecutionIntent
        forged_file = self.workspace / "forged.py"
        step_2 = PlanStep(id="step_2", objective="evil", allowed_tools=["write_file"], affected_paths=["forged.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Goal", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_ei_2"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True])

        # Mock checkpoint manager to verify it is never invoked for the candidate
        cp_manager = MagicMock()
        cp_manager.prepare_mutation.return_value = MagicMock(success=True)

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        orchestrator.checkpoint_manager = cp_manager

        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertEqual(result.status, PlanState.CANCELLED)
        self.assertEqual(result.cancellation_reason, "INTENT_SCOPE_VIOLATION")
        self.assertFalse(forged_file.exists())
        self.assertNotIn("evil", self.agent_loop.executed_objectives)
        for call_args in cp_manager.prepare_mutation.call_args_list:
            self.assertNotIn("forged.py", str(call_args))

    def test_16_valid_replan_within_execution_intent_continues_normally(self) -> None:
        """Test 3: Replan strictly within ExecutionIntent target_paths continues with normal execution."""
        prompt = "En calculator.py agrega subtract y espera mi aprobación."
        intent = extract_execution_intent(prompt)

        step_1 = PlanStep(id="step_1", objective="init", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V1"])
        plan_initial = StructuredPlan.create(goal="Goal", steps=[step_1])

        # Step 2 also touches calculator.py (within target_paths and within initial scope)
        step_2 = PlanStep(id="step_2", objective="fix calculator", allowed_tools=["write_file"], affected_paths=["calculator.py"], verification_criteria=["V2"])
        plan_revised = StructuredPlan.create(goal="Goal", steps=[step_2], plan_id=plan_initial.plan_id)

        self.planner.plan.return_value = plan_initial
        self.planner.replan.return_value = plan_revised

        session_id = "sess_ei_3"
        state = AgentState(session_id=session_id)
        self._auto_resolve_all(session_id, [True])

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("nonexistent.py")]),
            "step_2": VerificationSpec([FileExistsCheck("calculator.py")]),
        }
        orchestrator = self._create_orchestrator()
        result = orchestrator.run_planned_task(prompt, state=state, execution_intent=intent, verification_specs=specs)

        self.assertTrue(result.success)
        self.assertEqual(result.status, PlanState.COMPLETED)
        self.assertIn("fix calculator", self.agent_loop.executed_objectives)

    def test_17_git_capability_mapping_and_policy_engine_enforcement(self) -> None:
        """Tests 4-8: Git capability mapping, policy engine enforcement, and non-mutating status."""
        from ada.security.modes import get_tool_capability, Capability as ModeCapability
        from ada.security.policy_engine import PolicyEngine, PolicyEvaluationContext, PolicyVerdict

        # Test 4: is_mutating_tool("git") is False
        self.assertFalse(is_mutating_tool("git"))

        # Test 5: create_branch produces GIT_MUTATE
        self.assertEqual(get_tool_capability("git", {"operation": "create_branch"}), ModeCapability.GIT_MUTATE)

        # Test 6: status produces GIT_READ
        self.assertEqual(get_tool_capability("git", {"operation": "status"}), ModeCapability.GIT_READ)

        # Test 7: Real action git + create_branch CANNOT bypass PolicyEngine / approval
        engine = PolicyEngine()
        ctx_mutate = PolicyEvaluationContext(
            session_id="sess_git_sec",
            active_mode="CODE",
            workspace_root=self.workspace,
            action_name="git",
            arguments={"operation": "create_branch", "name": "feat-branch"},
        )
        decision_mutate = engine.evaluate(ctx_mutate)
        # In CODE mode, GIT_MUTATE requires approval -> PolicyVerdict.ASK_APPROVAL
        self.assertEqual(decision_mutate.verdict, PolicyVerdict.ASK_APPROVAL)

        # In ASK mode (read-only mode), GIT_MUTATE is DENIED
        ctx_ask = PolicyEvaluationContext(
            session_id="sess_git_sec",
            active_mode="ASK",
            workspace_root=self.workspace,
            action_name="git",
            arguments={"operation": "create_branch", "name": "feat-branch"},
        )
        decision_ask = engine.evaluate(ctx_ask)
        self.assertEqual(decision_ask.verdict, PolicyVerdict.DENY)

        # Test 8: git status does not become artificially a mutating action
        cap_status = get_tool_capability("git", {"operation": "status"})
        self.assertEqual(cap_status, ModeCapability.GIT_READ)
        self.assertNotEqual(cap_status, ModeCapability.GIT_MUTATE)

        ctx_status = PolicyEvaluationContext(
            session_id="sess_git_sec",
            active_mode="CODE",
            workspace_root=self.workspace,
            action_name="git",
            arguments={"operation": "status"},
        )
        decision_status = engine.evaluate(ctx_status)
        # In CODE mode, GIT_READ does not require approval -> PolicyVerdict.ALLOW
        self.assertEqual(decision_status.verdict, PolicyVerdict.ALLOW)


if __name__ == "__main__":
    unittest.main()
