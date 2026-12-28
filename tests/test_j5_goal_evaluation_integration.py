"""
Phase J.5 — Goal Evaluation Integration Test Suite.
Tests the integration of Goal, AcceptanceCriteria, Plan, Step Verification,
EvidenceBundle, DeterministicGoalEvaluator, and OrchestratorResult.
"""

from pathlib import Path
import pytest
import tempfile
import uuid

from ada.domain.goal import (
    Goal,
    AcceptanceCriterion,
    AcceptanceCriteriaType,
    GoalStatus,
    CriterionStatus,
    GoalEvaluationResult,
)
from ada.domain.plan import StructuredPlan, PlanStep, PlanState, PlanStepState
from ada.recovery.evidence import EvidenceCollector, EvidenceBundle
from ada.evaluation.evaluator import DeterministicGoalEvaluator
from ada.verification.engine import (
    VerificationEngine,
    VerificationSpec,
    FileExistsCheck,
)
from ada.core.models import Project, Task


class DummyPlanner:
    def __init__(self, plan_to_return=None):
        self.plan_to_return = plan_to_return

    def plan(self, goal, extra_context=None, execution_intent=None):
        if self.plan_to_return:
            return self.plan_to_return
        step = PlanStep(
            id="step_1",
            objective="Create sample file",
            affected_paths=["sample.txt"],
            allowed_tools=["write_file"],
            verification_criteria=["Ensure sample.txt exists"],
        )
        return StructuredPlan.create(goal=goal.statement, steps=[step])


class DummyAgentLoop:
    def __init__(self, output="Step completed", create_files=None, workspace=None):
        self.output = output
        self.create_files = create_files or []
        self.workspace = workspace

    def run(self, step=None, project_context=None, **kwargs):
        ws_str = self.workspace or (project_context.workspace if project_context and hasattr(project_context, "workspace") else None)
        if ws_str and self.create_files:
            ws = Path(ws_str)
            for f in self.create_files:
                target_f = ws / f
                target_f.parent.mkdir(parents=True, exist_ok=True)
                target_f.write_text("content created by step turn")
        return self.output


class DummyValidator:
    def validate(self, plan):
        pass


def test_j5_t1_evidence_collector_correct_verification_signature():
    """
    TEST 1: EvidenceCollector calls VerificationEngine.verify with valid (project, task, spec).
    Fixes signature mismatch where ver_spec was passed as first positional arg.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        ws = Path(tmp_dir).resolve()
        test_file = ws / "target.txt"
        test_file.write_text("hello world")

        project = Project(project_id="proj_1", name="Test Project", workspace=str(ws))
        task = Task.create(project_id="proj_1", title="Test Task")
        vspec = VerificationSpec(checks=[FileExistsCheck("target.txt")])
        vengine = VerificationEngine()

        collector = EvidenceCollector()
        bundle = collector.collect(
            session_id="sess_123",
            workspace_root=str(ws),
            target_paths=["target.txt"],
            project=project,
            task=task,
            verification_engine=vengine,
            verification_spec=vspec,
        )

        assert isinstance(bundle, EvidenceBundle)
        assert "target.txt" in bundle.workspace_facts
        assert bundle.workspace_facts["target.txt"].exists is True
        assert len(bundle.verification_facts) > 0
        assert "error" not in bundle.verification_facts


def test_j5_t2_evidence_collector_receives_structured_target_paths():
    """
    TEST 2: EvidenceCollector receives workspace root, structured target paths, and project/task.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        ws = Path(tmp_dir).resolve()
        (ws / "file_a.txt").write_text("content A")

        project = Project(project_id="p1", name="Proj", workspace=str(ws))
        task = Task.create(project_id="p1", title="Task 1")

        collector = EvidenceCollector()
        bundle = collector.collect(
            session_id="sess_456",
            workspace_root=str(ws),
            target_paths=["file_a.txt", "file_b.txt"],
            project=project,
            task=task,
        )

        assert "file_a.txt" in bundle.workspace_facts
        assert bundle.workspace_facts["file_a.txt"].exists is True
        assert "file_b.txt" in bundle.workspace_facts
        assert bundle.workspace_facts["file_b.txt"].exists is False


def test_j5_t3_goal_evaluator_receives_real_evidence_bundle():
    """
    TEST 3: DeterministicGoalEvaluator receives real EvidenceBundle and evaluates Goal.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        ws = Path(tmp_dir).resolve()
        (ws / "out.txt").write_text("result")

        criterion = AcceptanceCriterion(
            criterion_id="crit_1",
            description="Ensure out.txt exists",
            criteria_type=AcceptanceCriteriaType.EXPLICIT,
        )
        goal = Goal(statement="Produce output file", user_request="Produce output file", criteria=(criterion,))

        collector = EvidenceCollector()
        bundle = collector.collect(
            session_id="sess_789",
            workspace_root=str(ws),
            target_paths=["out.txt"],
        )

        evaluator = DeterministicGoalEvaluator()
        eval_result = evaluator.evaluate(goal, bundle)

        assert isinstance(eval_result, GoalEvaluationResult)
        assert eval_result.status == GoalStatus.FULFILLED
        assert len(eval_result.evaluations) == 1
        assert eval_result.evaluations[0].status == CriterionStatus.SATISFIED


def test_j5_t4_orchestrator_result_contains_goal_evaluation():
    """
    TEST 4: OrchestratorResult contains goal_evaluation populated after plan execution.
    """
    from ada.orchestrator import PlanDrivenOrchestrator

    with tempfile.TemporaryDirectory() as tmp_dir:
        ws = Path(tmp_dir).resolve()

        criterion = AcceptanceCriterion(
            criterion_id="crit_sample",
            description="Ensure sample.txt exists",
            criteria_type=AcceptanceCriteriaType.EXPLICIT,
        )
        goal = Goal(statement="Create sample file", user_request="Create sample file", criteria=(criterion,))

        step = PlanStep(
            id="step_1",
            objective="Create sample file",
            affected_paths=["sample.txt"],
            allowed_tools=["write_file"],
            verification_criteria=["Ensure sample.txt exists"],
        )
        plan = StructuredPlan.create(goal=goal.statement, steps=[step])

        orchestrator = PlanDrivenOrchestrator(
            planner=DummyPlanner(plan),
            agent_loop=DummyAgentLoop(workspace=str(ws), create_files=["sample.txt"]),
            verification_engine=VerificationEngine(),
            validator=DummyValidator(),
            workspace=str(ws),
        )

        result = orchestrator.run_planned_task(objective=goal)
        if not result.success:
            st_res = result.step_results.get("step_1")
            print("STEP VERIFICATION DETAILS:", st_res.verification_result.to_dict() if st_res else "No step_1 result")

        assert result.success is True
        assert hasattr(result, "goal_evaluation")
        assert result.goal_evaluation is not None
        assert isinstance(result.goal_evaluation, GoalEvaluationResult)
        assert result.goal_evaluation.status == GoalStatus.FULFILLED


def test_j5_t5_plan_completion_does_not_equal_goal_completion():
    """
    TEST 5: Even if step verification passes (e.g. auxiliary file exists), Goal remains UNFULFILLED
    and OrchestratorResult.success MUST be False when physical evidence fails goal criteria.
    """
    from ada.orchestrator import PlanDrivenOrchestrator

    with tempfile.TemporaryDirectory() as tmp_dir:
        ws = Path(tmp_dir).resolve()
        (ws / "aux.txt").write_text("aux", encoding="utf-8")
        # required_output.txt is NOT created on disk

        criterion = AcceptanceCriterion(
            criterion_id="crit_missing",
            description="Ensure required_output.txt exists",
            criteria_type=AcceptanceCriteriaType.EXPLICIT,
        )
        goal = Goal(statement="Produce output", user_request="Produce output", criteria=(criterion,))

        step = PlanStep(
            id="step_1",
            objective="Do work",
            affected_paths=[],
            allowed_tools=["read_files"],
            verification_criteria=["aux.txt exists"],
        )
        plan = StructuredPlan.create(goal=goal.statement, steps=[step])

        orchestrator = PlanDrivenOrchestrator(
            planner=DummyPlanner(plan),
            agent_loop=DummyAgentLoop("Did nothing"),
            verification_engine=VerificationEngine(),
            validator=DummyValidator(),
            workspace=str(ws),
        )

        result = orchestrator.run_planned_task(
            objective=goal,
            verification_specs={"step_1": VerificationSpec([FileExistsCheck("aux.txt")])},
        )

        # Step succeeded, but Goal evaluation is binding: UNFULFILLED -> result.success MUST be False
        assert result.step_results["step_1"].status == PlanStepState.COMPLETED
        assert result.success is False
        assert result.status != PlanState.COMPLETED
        assert result.goal_evaluation is not None
        assert result.goal_evaluation.status == GoalStatus.UNFULFILLED


def test_j5_t6_unknown_remains_unknown():
    """
    TEST 6: Abstract or unsupported semantic criteria yield CriterionStatus.UNKNOWN and GoalStatus.UNKNOWN.
    Does NOT convert UNKNOWN to FAILED or FULFILLED, and NEVER declares result.success=True.
    """
    from ada.orchestrator import PlanDrivenOrchestrator

    with tempfile.TemporaryDirectory() as tmp_dir:
        ws = Path(tmp_dir).resolve()
        (ws / "parser.py").write_text("x = 1\n", encoding="utf-8")

        criterion = AcceptanceCriterion(
            criterion_id="crit_abstract",
            description="Refactor parser module to reduce complexity",
            criteria_type=AcceptanceCriteriaType.EXPLICIT,
        )
        goal = Goal(statement="Refactor parser", user_request="Refactor parser", criteria=(criterion,))

        step = PlanStep(
            id="step_1",
            objective="Refactor code",
            affected_paths=[],
            allowed_tools=["write_file"],
            verification_criteria=["parser.py exists"],
        )
        plan = StructuredPlan.create(goal=goal.statement, steps=[step])

        orchestrator = PlanDrivenOrchestrator(
            planner=DummyPlanner(plan),
            agent_loop=DummyAgentLoop("Refactored code"),
            verification_engine=VerificationEngine(),
            validator=DummyValidator(),
            workspace=str(ws),
        )

        result = orchestrator.run_planned_task(
            objective=goal,
            verification_specs={"step_1": VerificationSpec([FileExistsCheck("parser.py")])},
        )

        assert result.success is False
        assert result.status == PlanState.BLOCKED
        assert result.goal_evaluation is not None
        assert result.goal_evaluation.status == GoalStatus.UNKNOWN
        assert result.goal_evaluation.evaluations[0].status == CriterionStatus.UNKNOWN
