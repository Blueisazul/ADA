"""
ADA Phase 1.1 — Real End-to-End Integration Test Suite.
Traverses the real production stack without mocking core orchestration/governance/persistence:
HostController -> PlanDrivenOrchestrator -> AgentLoop -> ToolDispatcher -> PolicyEngine
-> LocalRuntime -> SQLiteSessionStore -> VerificationEngine -> DeterministicGoalEvaluator.

100% offline/local (uses deterministic local ModelProvider stub only; zero external services).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional
import tempfile

import pytest

from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.checkpoint.manager import CheckpointManager
from ada.core.controller import HostController
from ada.core.models import Project, Task
from ada.core.router import ExecutionRouter
from ada.domain.goal import (
    AcceptanceCriteriaType,
    AcceptanceCriterion,
    CriterionStatus,
    Goal,
    GoalStatus,
    RecommendedAction,
)
from ada.domain.plan import PlanState, PlanStep, PlanStepState, StructuredPlan
from ada.evaluation.evaluator import DeterministicGoalEvaluator
from ada.events.stream import EventStream
from ada.models.base import ModelResponse, ToolCall
from ada.models.capabilities import ModelCapabilities
from ada.orchestrator import PlanDrivenOrchestrator
from ada.planning.policy import extract_execution_intent
from ada.planning.validator import PlanValidator
from ada.recovery.evidence import EvidenceCollector
from ada.security.capabilities import Capability as LegacyCapability
from ada.security.modes import Capability, get_tool_capability
from ada.security.permissions import Policy
from ada.security.policy_engine import PolicyEngine, PolicyEvaluationContext, PolicyVerdict
from ada.sessions.sqlite import SQLiteSessionStore
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.bootstrap import build_canonical_tool_registry
from ada.tools.dispatcher import ToolDispatcher
from ada.verification.engine import (
    FileContainsCheck,
    FileExistsCheck,
    VerificationEngine,
    VerificationSpec,
    VerificationStatus,
)


class ScriptedModelProvider:
    """Deterministic offline ModelProvider executing scripted tool calls then stopping."""

    def __init__(self, tool_calls_sequence: List[List[ToolCall]], final_text: str = "Done.") -> None:
        self.model = "local-scripted-model"
        self.capabilities = ModelCapabilities(tool_calling=True, structured_output=True)
        self._seq = list(tool_calls_sequence)
        self._final_text = final_text
        self.calls_made: int = 0
        self.seen_tool_names: List[List[str]] = []

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> ModelResponse:
        self.calls_made += 1
        names = [
            (t.get("function") or {}).get("name", t.get("name", ""))
            for t in (tools or [])
        ]
        self.seen_tool_names.append(names)
        if self._seq:
            next_calls = self._seq.pop(0)
            if next_calls:
                return ModelResponse(text="Executing tool call", tool_calls=tuple(next_calls), finish_reason="tool_calls")
        return ModelResponse(text=self._final_text, tool_calls=(), finish_reason="stop")

    def check_connection(self) -> None:
        return None


class StaticStructuredPlanner:
    """Deterministic planner returning a pre-built StructuredPlan (and optional revised plan)."""

    def __init__(self, initial_plan: StructuredPlan, revised_plan: Optional[StructuredPlan] = None) -> None:
        self._initial_plan = initial_plan
        self._revised_plan = revised_plan
        self.replan_calls: int = 0

    def plan(self, goal: Goal, extra_context: str = "", execution_intent: Any = None) -> StructuredPlan:
        return self._initial_plan

    def replan(self, previous_plan: StructuredPlan, failed_step: PlanStep, evidence: str, reason: str) -> StructuredPlan:
        self.replan_calls += 1
        if self._revised_plan is not None:
            return self._revised_plan
        return previous_plan


def _build_real_stack(
    workspace: Path,
    model: ScriptedModelProvider,
    planner: StaticStructuredPlanner,
    auto_approve: bool = True,
    max_plan_revisions: int = 1,
) -> tuple[HostController, PlanDrivenOrchestrator, SQLiteSessionStore, ToolDispatcher]:
    policy = Policy(
        workspace_root=workspace,
        capabilities=frozenset({
            LegacyCapability.READ_FILES,
            LegacyCapability.WRITE_FILES,
            LegacyCapability.EXECUTE_COMMANDS,
            LegacyCapability.USE_GIT,
            LegacyCapability.ACCESS_NETWORK,
            LegacyCapability.QUERY_MODELS,
        }),
    )
    registry = build_canonical_tool_registry(workspace=workspace, policy=policy)
    policy_engine = PolicyEngine(policy)
    event_stream = EventStream()
    checkpoint_manager = CheckpointManager(workspace, event_stream=event_stream)
    approval_mgr = ApprovalManager(callback=(lambda _prompt: auto_approve))
    audit = AuditLog(workspace / ".ada" / "audit.jsonl")

    dispatcher = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=approval_mgr,
        audit=audit,
        checkpoint_manager=checkpoint_manager,
        policy_engine=policy_engine,
        active_mode="CODE",
    )
    loop = AgentLoop(model=model, dispatcher=dispatcher, workspace=str(workspace), event_stream=event_stream)
    validator = PlanValidator(workspace=workspace, tool_registry=registry)
    verifier = VerificationEngine(workspace)

    orchestrator = PlanDrivenOrchestrator(
        planner=planner,
        agent_loop=loop,
        verification_engine=verifier,
        validator=validator,
        workspace=workspace,
        max_plan_revisions=max_plan_revisions,
        event_stream=event_stream,
        checkpoint_manager=checkpoint_manager,
        policy_engine=policy_engine,
        evidence_collector=EvidenceCollector(),
        goal_evaluator=DeterministicGoalEvaluator(),
    )
    router = ExecutionRouter(loop, orchestrator)
    store = SQLiteSessionStore(workspace / ".ada" / "sessions.sqlite3")
    controller = HostController(
        workspace_path=workspace,
        router=router,
        session_store=store,
        event_stream=event_stream,
    )
    return controller, orchestrator, store, dispatcher


def test_shell_tool_policy_capability_governed_across_modes(tmp_path: Path) -> None:
    """Task B: 'shell' is mapped to EXECUTE_COMMAND; denied in ASK/ARCHITECT, asks approval in CODE."""
    assert get_tool_capability("shell") == Capability.EXECUTE_COMMAND

    engine = PolicyEngine()
    for mode, expected in (
        ("ASK", PolicyVerdict.DENY),
        ("ARCHITECT", PolicyVerdict.DENY),
        ("CODE", PolicyVerdict.ASK_APPROVAL),
    ):
        decision = engine.evaluate(
            PolicyEvaluationContext(
                session_id="sess_shell",
                active_mode=mode,
                workspace_root=tmp_path,
                action_name="shell",
                arguments={"executable": "python", "arguments": ["--version"]},
            )
        )
        assert decision.verdict == expected, f"Expected {expected} in {mode}, got {decision}"


def test_e2e_empty_verification_spec_returns_unverified_never_passes(tmp_path: Path) -> None:
    """Task D: Empty VerificationSpec MUST return UNVERIFIED and passed=False."""
    engine = VerificationEngine(tmp_path)
    proj = Project(name="P", workspace=str(tmp_path))
    task = Task(task_id="t1", project_id=proj.project_id, title="Empty check test")

    res = engine.verify(project=proj, task=task, spec=VerificationSpec([]))
    assert res.passed is False
    assert res.status == VerificationStatus.UNVERIFIED


def test_host_controller_wires_session_store_and_recovers_session(tmp_path: Path) -> None:
    """Task C: HostController injects SQLiteSessionStore into Orchestrator and ToolDispatcher and recovers sessions."""
    plan = StructuredPlan.create(
        goal="Inspect workspace",
        steps=[PlanStep(id="s1", objective="List files", allowed_tools=["list_files"], verification_criteria=["listed"])],
    )
    model = ScriptedModelProvider([])
    planner = StaticStructuredPlanner(plan)
    controller, orchestrator, store, dispatcher = _build_real_stack(tmp_path, model, planner)

    assert orchestrator.session_store is store
    assert dispatcher.session_store is store
    assert orchestrator.policy_engine is dispatcher.policy_engine

    session_state = controller.start_session(session_id="sess_persist_1", mode="CODE")
    assert session_state.session_id == "sess_persist_1"
    loaded = store.load("sess_persist_1")
    assert loaded is not None
    assert loaded.session_id == "sess_persist_1"


def test_e2e_governed_planned_execution_persists_attempts_and_fulfills_goal(tmp_path: Path) -> None:
    """
    Task B + C + D + E + F:
    Real end-to-end flow: HostController -> PlanDrivenOrchestrator -> AgentLoop -> ToolDispatcher
    -> PolicyEngine -> LocalRuntime -> SQLiteSessionStore -> VerificationEngine -> GoalEvaluator.
    """
    criterion = AcceptanceCriterion(
        criterion_id="crit_hello_exists",
        description="Ensure hello.py exists",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(
        statement="Create hello.py module",
        user_request="Create hello.py module",
        criteria=(criterion,),
    )
    step = PlanStep(
        id="step_1",
        objective="Create hello.py with greet function",
        allowed_tools=["apply_patch"],
        affected_paths=["hello.py"],
        verification_criteria=["hello.py created and syntactically valid"],
    )
    plan = StructuredPlan.create(goal=goal.statement, steps=[step])

    model = ScriptedModelProvider([
        [ToolCall(id="tc_1", name="apply_patch", arguments={"path": "hello.py", "content": "def greet():\n    return 'hi'\n"})],
    ])
    planner = StaticStructuredPlanner(plan)
    controller, orchestrator, store, _dispatcher = _build_real_stack(tmp_path, model, planner, max_plan_revisions=0)

    session_state = controller.start_session(session_id="sess_e2e_ok", mode="CODE")
    agent_state = AgentState(session_id=session_state.session_id)
    intent = extract_execution_intent("Create hello.py", active_mode="CODE")

    result = orchestrator.run_planned_task(
        objective=goal,
        state=agent_state,
        execution_intent=intent,
    )

    # 1. Physical file created
    assert (tmp_path / "hello.py").exists()
    # 2. AgentLoop filtered tool definitions to step.allowed_tools
    assert model.seen_tool_names[0] == ["apply_patch"]
    # 3. ExecutionAttempt persisted and updated to COMPLETED in SQLiteSessionStore
    attempts = store.list_execution_attempts("sess_e2e_ok")
    assert len(attempts) == 1
    assert attempts[0].step_id == "step_1"
    assert attempts[0].plan_id == plan.plan_id
    assert attempts[0].status == "COMPLETED"
    # 4. Step verification & binding GoalEvaluation succeeded
    assert result.step_results["step_1"].verification_result is not None
    assert result.step_results["step_1"].verification_result.passed is True
    assert result.goal_evaluation is not None
    assert result.goal_evaluation.status == GoalStatus.FULFILLED
    assert result.goal_evaluation.recommended_action == RecommendedAction.COMPLETE
    assert result.status == PlanState.COMPLETED
    assert result.success is True


def test_e2e_scope_violation_denied_through_agent_loop_and_policy_engine(tmp_path: Path) -> None:
    """
    Task B + F:
    When AgentLoop attempts to mutate a path outside AuthorizedPlanScope during a planned step,
    PolicyEngine MUST deny it fail-closed and the file MUST NOT be created.
    """
    criterion = AcceptanceCriterion(
        criterion_id="crit_allowed",
        description="Ensure allowed.py exists",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Create allowed.py", user_request="Create allowed.py", criteria=(criterion,))
    step = PlanStep(
        id="step_1",
        objective="Create allowed.py",
        allowed_tools=["apply_patch"],
        affected_paths=["allowed.py"],
        verification_criteria=["allowed.py created"],
    )
    plan = StructuredPlan.create(goal=goal.statement, steps=[step])

    # Rogue model attempts to write outside the authorized scope
    model = ScriptedModelProvider([
        [ToolCall(id="tc_rogue", name="apply_patch", arguments={"path": "outside_scope.py", "content": "pwned = True\n"})],
    ])
    planner = StaticStructuredPlanner(plan)
    controller, orchestrator, _store, _dispatcher = _build_real_stack(tmp_path, model, planner, max_plan_revisions=0)

    session_state = controller.start_session(session_id="sess_e2e_deny", mode="CODE")
    agent_state = AgentState(session_id=session_state.session_id)
    intent = extract_execution_intent("Create allowed.py", active_mode="CODE")

    result = orchestrator.run_planned_task(objective=goal, state=agent_state, execution_intent=intent)

    assert not (tmp_path / "outside_scope.py").exists()
    assert not (tmp_path / "allowed.py").exists()
    assert result.success is False
    assert result.status == PlanState.FAILED
    assert result.goal_evaluation is not None
    assert result.goal_evaluation.status == GoalStatus.UNFULFILLED


def test_e2e_binding_goal_evaluation_blocks_unknown_and_triggers_replan_on_unfulfilled(tmp_path: Path) -> None:
    """
    Task E + F:
    1) UNFULFILLED goal triggers replanning (and fails if still unfulfilled).
    2) UNKNOWN goal sets PlanState.BLOCKED with WAIT_FOR_USER and success=False.
    """
    (tmp_path / "aux.txt").write_text("present", encoding="utf-8")

    # Case 1: UNFULFILLED -> triggers replan
    crit_missing = AcceptanceCriterion(
        criterion_id="crit_target",
        description="Ensure target.txt exists",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal_unfulfilled = Goal(statement="Produce target.txt", user_request="Produce target.txt", criteria=(crit_missing,))
    step1 = PlanStep(id="step_1", objective="Check aux", allowed_tools=["list_files"], affected_paths=[], verification_criteria=["aux exists"])
    plan1 = StructuredPlan.create(goal=goal_unfulfilled.statement, steps=[step1])

    model1 = ScriptedModelProvider([])
    planner1 = StaticStructuredPlanner(plan1)
    controller1, orch1, _, _ = _build_real_stack(tmp_path, model1, planner1, max_plan_revisions=1)
    s1 = controller1.start_session(session_id="sess_unfulfilled", mode="CODE")

    res1 = orch1.run_planned_task(
        objective=goal_unfulfilled,
        state=AgentState(session_id=s1.session_id),
        verification_specs={"step_1": VerificationSpec([FileExistsCheck("aux.txt")])},
    )
    assert planner1.replan_calls >= 1
    assert res1.success is False
    assert res1.goal_evaluation is not None
    assert res1.goal_evaluation.status == GoalStatus.UNFULFILLED

    # Case 2: UNKNOWN -> BLOCKED + WAIT_FOR_USER, never success=True
    crit_unknown = AcceptanceCriterion(
        criterion_id="crit_vague",
        description="Improve overall code elegance",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal_unknown = Goal(statement="Improve code elegance", user_request="Improve code elegance", criteria=(crit_unknown,))
    step2 = PlanStep(id="step_1", objective="Inspect aux", allowed_tools=["list_files"], affected_paths=[], verification_criteria=["aux exists"])
    plan2 = StructuredPlan.create(goal=goal_unknown.statement, steps=[step2])

    model2 = ScriptedModelProvider([])
    planner2 = StaticStructuredPlanner(plan2)
    controller2, orch2, _, _ = _build_real_stack(tmp_path, model2, planner2, max_plan_revisions=1)
    s2 = controller2.start_session(session_id="sess_unknown", mode="CODE")

    res2 = orch2.run_planned_task(
        objective=goal_unknown,
        state=AgentState(session_id=s2.session_id),
        verification_specs={"step_1": VerificationSpec([FileExistsCheck("aux.txt")])},
    )
    assert res2.success is False
    assert res2.status == PlanState.BLOCKED
    assert res2.goal_evaluation is not None
    assert res2.goal_evaluation.status == GoalStatus.UNKNOWN
    assert res2.goal_evaluation.recommended_action == RecommendedAction.WAIT_FOR_USER


def test_criterion_id_links_verification_check_to_goal_evaluation(tmp_path: Path) -> None:
    """
    Task D + E:
    VerificationCheck linked via criterion_id propagates into EvidenceBundle.verification_facts
    and satisfies the matching AcceptanceCriterion deterministically.
    """
    (tmp_path / "report.txt").write_text("MARKER_OK", encoding="utf-8")

    crit = AcceptanceCriterion(
        criterion_id="crit_marker_verified",
        description="Report contains required marker",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Verify report marker", user_request="Verify report marker", criteria=(crit,))
    step = PlanStep(id="step_1", objective="Verify report", allowed_tools=["read_files"], affected_paths=[], verification_criteria=["marker present"])
    plan = StructuredPlan.create(goal=goal.statement, steps=[step])

    model = ScriptedModelProvider([])
    planner = StaticStructuredPlanner(plan)
    controller, orchestrator, _, _ = _build_real_stack(tmp_path, model, planner, max_plan_revisions=0)
    s = controller.start_session(session_id="sess_crit_link", mode="CODE")

    chk = FileContainsCheck("report.txt", "MARKER_OK")
    chk.criterion_id = "crit_marker_verified"

    res = orchestrator.run_planned_task(
        objective=goal,
        state=AgentState(session_id=s.session_id),
        verification_specs={"step_1": VerificationSpec([chk])},
    )
    assert res.success is True
    assert res.status == PlanState.COMPLETED
    assert res.goal_evaluation is not None
    assert res.goal_evaluation.status == GoalStatus.FULFILLED
    assert res.goal_evaluation.evaluations[0].criterion_id == "crit_marker_verified"
    assert res.goal_evaluation.evaluations[0].status == CriterionStatus.SATISFIED


def test_e2e_host_controller_send_message_full_cycle_and_session_recovery(tmp_path: Path) -> None:
    """
    Task C + F:
    Full HostController.send_message() -> ExecutionRouter -> PlanDrivenOrchestrator -> AgentLoop
    -> ToolDispatcher -> PolicyEngine -> LocalRuntime -> SQLiteSessionStore -> VerificationEngine
    -> DeterministicGoalEvaluator cycle, followed by session recovery on a fresh HostController.
    """
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    step = PlanStep(
        id="step_fix",
        objective="Fix add() in calc.py",
        allowed_tools=["apply_patch"],
        affected_paths=["calc.py"],
        verification_criteria=["calc.py modified and valid Python"],
    )
    plan = StructuredPlan.create(goal="Fix bug in calc.py and run tests", steps=[step])
    model = ScriptedModelProvider([
        [ToolCall(id="tc_fix", name="apply_patch", arguments={"path": "calc.py", "content": "def add(a, b):\n    return a + b\n"})],
    ])
    planner = StaticStructuredPlanner(plan)
    controller, _orch, store, _disp = _build_real_stack(tmp_path, model, planner, max_plan_revisions=0)

    controller.start_session(session_id="sess_full_hc", mode="CODE")
    host_result = controller.send_message(
        session_id="sess_full_hc",
        prompt="Corrige el bug en calc.py y agrega la suma correcta",
    )

    assert host_result.mode_used == "planned_orchestration"
    assert host_result.success is True
    assert host_result.status == "completed"
    assert "Evaluación del objetivo: FULFILLED" in host_result.output
    assert "return a + b" in (tmp_path / "calc.py").read_text(encoding="utf-8")

    # Verify ExecutionAttempt persisted in SQLite
    attempts = store.list_execution_attempts("sess_full_hc")
    assert len(attempts) == 1
    assert attempts[0].step_id == "step_fix"
    assert attempts[0].status == "COMPLETED"

    # Verify session recovery with a brand-new HostController reading the same SQLite DB
    fresh_store = SQLiteSessionStore(tmp_path / ".ada" / "sessions.sqlite3")
    recovered = fresh_store.load("sess_full_hc")
    assert recovered is not None
    assert recovered.session_id == "sess_full_hc"
    assert len(recovered.messages) > 0
    assert len(fresh_store.list_execution_attempts("sess_full_hc")) == 1
