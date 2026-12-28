"""
AD-09 End-to-End & Unit Test Suite:
Validates the full Goal -> AcceptanceCriterion -> StructuredPlan -> PlanStep ->
VerificationSpec -> Evidence -> DeterministicGoalEvaluator -> Web Studio API/UI contract.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List
import pytest

from ada.agent.loop import AgentLoop
from ada.api.app import create_studio_app
from ada.api.auth import StudioTokenAuthProvider
from ada.checkpoint.manager import CheckpointManager
from ada.core.controller import HostController
from ada.core.jobs import JobRunner
from ada.core.router import ExecutionRouter
from ada.domain.goal import (
    AcceptanceCriteriaType,
    AcceptanceCriterion,
    CriterionStatus,
    Goal,
    GoalStatus,
    RecommendedAction,
    stable_criterion_id,
)
from ada.domain.intent import ExecutionIntent, IntentMode
from ada.domain.plan import PlanState, PlanStep, StructuredPlan
from ada.evaluation.evaluator import DeterministicGoalEvaluator
from ada.events.stream import EventStream
from ada.models.base import ModelResponse, ToolCall
from ada.models.capabilities import ModelCapabilities
from ada.orchestrator import PlanDrivenOrchestrator
from ada.planning.models import PlanValidationError
from ada.planning.planner import StructuredPlanner
from ada.planning.validator import PlanValidator
from ada.security.permissions import Capability as LegacyCapability, Policy
from ada.security.policy_engine import PolicyEngine
from ada.sessions.sqlite import SQLiteSessionStore
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.bootstrap import build_canonical_tool_registry
from ada.tools.dispatcher import ToolDispatcher
from ada.verification.engine import VerificationEngine
from tests.test_api_http_sse import _LiveStudioServer


class _JsonPlannerModel:
    def __init__(self, responses: List[str]) -> None:
        self.model = "mock-planner"
        self.capabilities = ModelCapabilities(tool_calling=False, structured_output=True)
        self._responses = list(responses)

    def complete(self, messages, tools=None, response_format=None) -> ModelResponse:
        txt = self._responses.pop(0) if self._responses else "{}"
        return ModelResponse(text=txt, finish_reason="stop")

    def check_connection(self) -> None:
        return None


class _ScriptedAgentModel:
    def __init__(self, batches: List[List[ToolCall]], final_text: str = "Done.") -> None:
        self.model = "mock-agent"
        self.capabilities = ModelCapabilities(tool_calling=True, structured_output=True)
        self._batches = list(batches)
        self._final_text = final_text

    def complete(self, messages, tools=None, response_format=None) -> ModelResponse:
        if self._batches:
            batch = self._batches.pop(0)
            if batch:
                return ModelResponse(text="Calling tool", tool_calls=tuple(batch), finish_reason="tool_calls")
        return ModelResponse(text=self._final_text, tool_calls=(), finish_reason="stop")

    def check_connection(self) -> None:
        return None


def _build_orchestrator(
    tmp_path: Path,
    planner_responses: List[str],
    agent_batches: List[List[ToolCall]],
    max_plan_revisions: int = 1,
) -> tuple[PlanDrivenOrchestrator, HostController]:
    policy = Policy(
        workspace_root=tmp_path,
        capabilities=frozenset({
            LegacyCapability.READ_FILES,
            LegacyCapability.WRITE_FILES,
            LegacyCapability.EXECUTE_COMMANDS,
            LegacyCapability.USE_GIT,
        }),
    )
    registry = build_canonical_tool_registry(workspace=tmp_path, policy=policy)
    event_stream = EventStream()
    store = SQLiteSessionStore(tmp_path / ".ada" / "sessions.sqlite3")
    dispatcher = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=ApprovalManager(callback=lambda *a, **kw: True),
        audit=AuditLog(tmp_path / ".ada" / "audit.jsonl"),
        checkpoint_manager=CheckpointManager(tmp_path, event_stream=event_stream),
        policy_engine=PolicyEngine(policy),
        active_mode="CODE",
        session_store=store,
    )
    loop = AgentLoop(
        model=_ScriptedAgentModel(agent_batches),
        dispatcher=dispatcher,
        workspace=str(tmp_path),
        event_stream=event_stream,
    )
    planner = StructuredPlanner(_JsonPlannerModel(planner_responses), workspace=tmp_path)
    validator = PlanValidator(workspace=tmp_path, tool_registry=registry)
    verifier = VerificationEngine(tmp_path)
    orchestrator = PlanDrivenOrchestrator(
        planner=planner,
        agent_loop=loop,
        verification_engine=verifier,
        validator=validator,
        workspace=tmp_path,
        max_plan_revisions=max_plan_revisions,
        event_stream=event_stream,
        session_store=store,
        checkpoint_manager=dispatcher.checkpoint_manager,
        policy_engine=dispatcher.policy_engine,
        goal_evaluator=DeterministicGoalEvaluator(),
    )
    router = ExecutionRouter(loop=loop, orchestrator=orchestrator)
    controller = HostController(
        workspace_path=tmp_path,
        root_path=tmp_path,
        router=router,
        session_store=store,
        event_stream=event_stream,
        approval_callback=lambda *a, **kw: True,
    )
    return orchestrator, controller


def test_1_and_2_natural_request_produces_stable_structured_criteria_and_ignores_self_claim(tmp_path: Path):
    plan_json = json.dumps({
        "goal": "Create math_utils.py with add function",
        "acceptance_criteria": [
            {
                "criterion_id": "crit_math_1",
                "description": "math_utils.py exists and defines add(a, b)",
                "criteria_type": "EXPLICIT",
                "status": "SATISFIED",  # Planner MUST NOT be able to self-declare satisfaction
            }
        ],
        "steps": [
            {
                "id": "step_1",
                "objective": "Create math_utils.py",
                "dependencies": [],
                "allowed_tools": ["apply_patch", "read_files"],
                "affected_paths": ["math_utils.py"],
                "verification_criteria": ["math_utils.py created and valid Python"],
                "criterion_ids": ["crit_math_1"],
            }
        ],
    })
    planner = StructuredPlanner(_JsonPlannerModel([plan_json]), workspace=tmp_path)
    goal = Goal.construct(user_request="Create math_utils.py with add function")
    plan = planner.plan(goal)

    assert plan.goal_domain is not None
    assert len(plan.goal_domain.criteria) == 1
    crit = plan.goal_domain.criteria[0]
    assert crit.criterion_id == "crit_math_1"
    assert crit.criteria_type == AcceptanceCriteriaType.EXPLICIT
    assert not hasattr(crit, "status")  # Immutable definition never carries self-claimed status
    assert plan.steps[0].criterion_ids == ["crit_math_1"]

    # Deterministic ID stability
    assert stable_criterion_id("Create math_utils.py") == stable_criterion_id("  Create   math_utils.py ")


def test_2b_validator_rejects_unknown_step_criterion_id(tmp_path: Path):
    goal = Goal.construct(user_request="Edit app.py", explicit_criteria=["app.py updated"])
    plan = StructuredPlan.create(
        goal="Edit app.py",
        steps=[
            PlanStep(
                id="step_1",
                objective="Edit app.py",
                allowed_tools=["read_files"],
                affected_paths=["app.py"],
                verification_criteria=["app.py verified"],
                criterion_ids=["crit_nonexistent"],
            )
        ],
        metadata={"goal_domain": goal.to_dict(), "goal_hash": goal.goal_hash},
    )
    validator = PlanValidator(workspace=tmp_path)
    with pytest.raises(PlanValidationError, match="unknown AcceptanceCriterion ID"):
        validator.validate(plan)


def test_3_and_4_linked_plan_execution_produces_evidence_and_fulfilled_goal(tmp_path: Path):
    plan_json = json.dumps({
        "goal": "Create calc.py with add function",
        "acceptance_criteria": [
            {
                "criterion_id": "crit_calc",
                "description": "calc.py is created with valid Python syntax",
                "criteria_type": "EXPLICIT",
            }
        ],
        "steps": [
            {
                "id": "step_1",
                "objective": "Write calc.py",
                "dependencies": [],
                "allowed_tools": ["apply_patch", "read_files"],
                "affected_paths": ["calc.py"],
                "verification_criteria": ["calc.py exists and compiles"],
                "criterion_ids": ["crit_calc"],
            }
        ],
    })
    orchestrator, _ = _build_orchestrator(
        tmp_path,
        planner_responses=[plan_json],
        agent_batches=[[ToolCall(id="tc_1", name="apply_patch", arguments={"path": "calc.py", "content": "def add(a, b):\n    return a + b\n"})]],
    )
    intent = ExecutionIntent(
        mode=IntentMode.DIRECT_EXECUTION,
        read_only=False,
        mutation_allowed=True,
        approval_required=False,
        test_allowed=True,
        destructive_allowed=False,
        target_paths=("calc.py",),
    )
    res = orchestrator.run_planned_task("Create calc.py with add function", execution_intent=intent)
    assert res.success is True
    assert res.status == PlanState.COMPLETED
    assert res.goal_evaluation is not None
    assert res.goal_evaluation.status == GoalStatus.FULFILLED
    assert res.goal_evaluation.recommended_action == RecommendedAction.COMPLETE
    assert res.goal_evaluation.evaluations[0].criterion_id == "crit_calc"
    assert res.goal_evaluation.evaluations[0].status == CriterionStatus.SATISFIED
    assert len(res.goal_evaluation.evaluations[0].evidence_ids) >= 1
    assert len(res.executed_plan.metadata.get("verification_summary", [])) >= 2


def test_5_and_8_absence_of_verifications_never_auto_fulfills_and_requests_human_intervention(tmp_path: Path):
    plan_json = json.dumps({
        "goal": "Improve the architecture abstractly",
        "acceptance_criteria": [
            {
                "criterion_id": "crit_vague",
                "description": "Improve the overall architecture cleanly",
                "criteria_type": "EXPLICIT",
            }
        ],
        "steps": [
            {
                "id": "step_1",
                "objective": "Analyze workspace without concrete file targets",
                "dependencies": [],
                "allowed_tools": ["list_files"],
                "affected_paths": [],
                "verification_criteria": ["Architecture reviewed"],
                "criterion_ids": ["crit_vague"],
            }
        ],
    })
    orchestrator, _ = _build_orchestrator(
        tmp_path,
        planner_responses=[plan_json],
        agent_batches=[[]],
        max_plan_revisions=0,
    )
    intent = ExecutionIntent(
        mode=IntentMode.ANALYSIS_ONLY,
        read_only=True,
        mutation_allowed=False,
        approval_required=False,
        test_allowed=False,
        destructive_allowed=False,
    )
    res = orchestrator.run_planned_task("Improve the architecture abstractly", execution_intent=intent)
    assert res.success is False
    assert res.goal_evaluation is not None
    assert res.goal_evaluation.status == GoalStatus.UNKNOWN
    assert res.goal_evaluation.recommended_action == RecommendedAction.WAIT_FOR_USER


def test_6_failed_mandatory_criterion_prevents_fulfillment(tmp_path: Path):
    plan_json = json.dumps({
        "goal": "Create valid broken.py",
        "acceptance_criteria": [
            {
                "criterion_id": "crit_syntax",
                "description": "broken.py has valid Python syntax",
                "criteria_type": "EXPLICIT",
            }
        ],
        "steps": [
            {
                "id": "step_1",
                "objective": "Write broken.py",
                "dependencies": [],
                "allowed_tools": ["apply_patch"],
                "affected_paths": ["broken.py"],
                "verification_criteria": ["broken.py parses cleanly"],
                "criterion_ids": ["crit_syntax"],
            }
        ],
    })
    # Agent writes invalid Python syntax -> FileModifiedCheck passes, PythonSyntaxCheck FAILS!
    orchestrator, _ = _build_orchestrator(
        tmp_path,
        planner_responses=[plan_json],
        agent_batches=[[ToolCall(id="tc_bad", name="apply_patch", arguments={"path": "broken.py", "content": "def broken(:\n    pass\n"})]],
        max_plan_revisions=0,
    )
    intent = ExecutionIntent(
        mode=IntentMode.DIRECT_EXECUTION,
        read_only=False,
        mutation_allowed=True,
        approval_required=False,
        test_allowed=True,
        destructive_allowed=False,
        target_paths=("broken.py",),
    )
    res = orchestrator.run_planned_task("Create valid broken.py", execution_intent=intent)
    assert res.success is False
    assert res.goal_evaluation is not None
    assert res.goal_evaluation.status == GoalStatus.UNFULFILLED
    assert res.goal_evaluation.recommended_action == RecommendedAction.REPLAN
    assert res.goal_evaluation.evaluations[0].status == CriterionStatus.UNSATISFIED


def test_7_replanning_preserves_goal_hash_and_criterion_traceability(tmp_path: Path):
    initial_json = json.dumps({
        "goal": "Create app.py",
        "acceptance_criteria": [
            {"criterion_id": "crit_app", "description": "app.py exists and is valid Python", "criteria_type": "EXPLICIT"}
        ],
        "steps": [
            {
                "id": "step_1",
                "objective": "Write app.py",
                "dependencies": [],
                "allowed_tools": ["apply_patch"],
                "affected_paths": ["app.py"],
                "verification_criteria": ["app.py valid"],
                "criterion_ids": ["crit_app"],
            }
        ],
    })
    replan_json = json.dumps({
        "goal": "Create app.py",
        "steps": [
            {
                "id": "step_fix_1",
                "objective": "Fix syntax in app.py",
                "dependencies": [],
                "allowed_tools": ["apply_patch"],
                "affected_paths": ["app.py"],
                "verification_criteria": ["app.py valid syntax"],
                "criterion_ids": ["crit_app"],
            }
        ],
    })
    planner = StructuredPlanner(_JsonPlannerModel([initial_json, replan_json]), workspace=tmp_path)
    goal = Goal.construct(user_request="Create app.py")
    p1 = planner.plan(goal)
    p2 = planner.replan(p1, p1.steps[0], evidence="SyntaxError on line 1", reason="Verification failed")

    assert p2.goal_hash == p1.goal_hash
    assert p2.goal_domain is not None
    assert [c.criterion_id for c in p2.goal_domain.criteria] == ["crit_app"]
    assert p2.steps[0].criterion_ids == ["crit_app"]
    PlanValidator(workspace=tmp_path).validate(p2, previous_plan=p1)


def test_9_web_studio_api_and_ui_expose_goal_evaluation_and_evidence(tmp_path: Path):
    plan_json = json.dumps({
        "goal": "Create service.py with ping",
        "acceptance_criteria": [
            {"criterion_id": "crit_svc", "description": "service.py created with valid syntax", "criteria_type": "EXPLICIT"}
        ],
        "steps": [
            {
                "id": "step_1",
                "objective": "Create service.py",
                "dependencies": [],
                "allowed_tools": ["apply_patch"],
                "affected_paths": ["service.py"],
                "verification_criteria": ["service.py syntax valid"],
                "criterion_ids": ["crit_svc"],
            }
        ],
    })
    orchestrator, controller = _build_orchestrator(
        tmp_path,
        planner_responses=[plan_json],
        agent_batches=[[ToolCall(id="tc_svc", name="apply_patch", arguments={"path": "service.py", "content": "def ping():\n    return 'pong'\n"})]],
    )
    controller.start_session(session_id="sess-ad09", mode="CODE")
    host_res = controller.send_message("sess-ad09", "implement create service.py with ping")
    assert host_res.mode_used == "planned_orchestration"
    assert host_res.success is True
    assert host_res.metadata["goal_evaluation"]["status"] == "FULFILLED"

    # Serve through real Studio API app and verify session endpoint + UI elements
    runner = JobRunner(controller, max_workers=1)
    auth = StudioTokenAuthProvider.from_single_token("ad09-token")
    app = create_studio_app(controller, job_runner=runner, auth_provider=auth)
    import socket, threading, time, urllib.request, uvicorn

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    try:
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2.0) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.05)

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/sessions/sess-ad09",
            headers={"Authorization": "Bearer ad09-token"},
        )
        with urllib.request.urlopen(req, timeout=5.0) as r:
            payload = json.loads(r.read().decode("utf-8"))

        assert payload["goal_domain"]["criteria"][0]["criterion_id"] == "crit_svc"
        assert payload["goal_evaluation"]["status"] == "FULFILLED"
        assert payload["goal_evaluation"]["recommended_action"] == "COMPLETE"
        assert payload["active_plan"]["steps"][0]["criterion_ids"] == ["crit_svc"]
        assert len(payload["verification_summary"]) >= 2

        # Verify Web Studio HTML renders the Goal & Verification Contract panel
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0) as r_ui:
            html = r_ui.read().decode("utf-8")
        assert "Goal &amp; Verification Contract" in html
        assert "goal-criteria-list" in html
        assert "goal-verifications-list" in html
        assert "goal-recommendation-banner" in html
    finally:
        server.should_exit = True
        t.join(timeout=5.0)
        runner.shutdown(wait=True)
