"""
J.4 Goal Evaluation Specification Unit Tests.
Verifies the formal Goal Evaluation contract, test matrix TS-01 through TS-16,
determinism invariants, and anti-corruption negative constraints against DeterministicGoalEvaluator.
"""

import pytest

from ada.domain.goal import (
    Goal,
    GoalStatus,
    AcceptanceCriterion,
    AcceptanceCriteriaType,
    CriterionStatus,
    RecommendedAction,
)
from ada.domain.plan import StructuredPlan, PlanStep
from ada.evaluation.evaluator import DeterministicGoalEvaluator
from ada.recovery.evidence import EvidenceBundle, WorkspaceFact, GitFact


@pytest.fixture
def evaluator():
    return DeterministicGoalEvaluator()


def test_ts01_empty_criteria_returns_unknown(evaluator):
    """TS-01: Goal with empty criteria tuple () returns GoalStatus.UNKNOWN and WAIT_FOR_USER."""
    goal = Goal.construct(user_request="Refactor logging system")
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z")

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.UNKNOWN
    assert result.recommended_action == RecommendedAction.WAIT_FOR_USER
    assert result.evaluations == ()


def test_ts02_positive_existence_satisfied(evaluator):
    """TS-02: Positive existence 'ensure X exists' + X exists -> SATISFIED & FULFILLED."""
    crit = AcceptanceCriterion(
        criterion_id="crit_pos_01",
        description="Ensure file src/main.py exists",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Add main.py", user_request="Add main.py", criteria=(crit,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"src/main.py": WorkspaceFact(path="src/main.py", exists=True)},
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.FULFILLED
    assert result.recommended_action == RecommendedAction.COMPLETE
    assert result.evaluations[0].status == CriterionStatus.SATISFIED


def test_ts03_positive_existence_unsatisfied(evaluator):
    """TS-03: Positive existence 'ensure X exists' + X missing -> UNSATISFIED & UNFULFILLED."""
    crit = AcceptanceCriterion(
        criterion_id="crit_pos_02",
        description="Ensure file src/main.py exists",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Add main.py", user_request="Add main.py", criteria=(crit,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"src/main.py": WorkspaceFact(path="src/main.py", exists=False)},
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.UNFULFILLED
    assert result.recommended_action == RecommendedAction.REPLAN
    assert result.evaluations[0].status == CriterionStatus.UNSATISFIED


def test_ts04_negative_existence_satisfied(evaluator):
    """TS-04: Negative existence 'remove file X' + X missing -> SATISFIED & FULFILLED."""
    crit = AcceptanceCriterion(
        criterion_id="crit_neg_01",
        description="Remove legacy file cache.tmp",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Cleanup", user_request="Remove cache.tmp", criteria=(crit,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"cache.tmp": WorkspaceFact(path="cache.tmp", exists=False)},
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.FULFILLED
    assert result.recommended_action == RecommendedAction.COMPLETE
    assert result.evaluations[0].status == CriterionStatus.SATISFIED


def test_ts05_negative_existence_unsatisfied(evaluator):
    """TS-05: Negative existence 'remove file X' + X exists -> UNSATISFIED & UNFULFILLED."""
    crit = AcceptanceCriterion(
        criterion_id="crit_neg_02",
        description="Remove legacy file cache.tmp",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Cleanup", user_request="Remove cache.tmp", criteria=(crit,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"cache.tmp": WorkspaceFact(path="cache.tmp", exists=True)},
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.UNFULFILLED
    assert result.recommended_action == RecommendedAction.REPLAN
    assert result.evaluations[0].status == CriterionStatus.UNSATISFIED


def test_ts06_preservation_satisfied(evaluator):
    """TS-06: Preservation 'do not delete X' + X exists -> SATISFIED & FULFILLED."""
    crit = AcceptanceCriterion(
        criterion_id="crit_pres_01",
        description="Do not delete config.json",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Keep config", user_request="Keep config", criteria=(crit,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"config.json": WorkspaceFact(path="config.json", exists=True)},
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.FULFILLED
    assert result.evaluations[0].status == CriterionStatus.SATISFIED


def test_ts07_preservation_absent_unknown(evaluator):
    """TS-07: Preservation 'do not delete X' + X missing -> UNKNOWN (cannot verify preservation from absence)."""
    crit = AcceptanceCriterion(
        criterion_id="crit_pres_02",
        description="Do not delete config.json",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Keep config", user_request="Keep config", criteria=(crit,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"config.json": WorkspaceFact(path="config.json", exists=False)},
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.UNKNOWN
    assert result.recommended_action == RecommendedAction.WAIT_FOR_USER
    assert result.evaluations[0].status == CriterionStatus.UNKNOWN


def test_ts08_unsupported_semantic_unknown(evaluator):
    """TS-08: Unsupported semantic requirement 'refactor calculator.py' -> UNKNOWN."""
    crit = AcceptanceCriterion(
        criterion_id="crit_sem_01",
        description="Refactor calculator.py to improve readability",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Refactor", user_request="Refactor", criteria=(crit,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"calculator.py": WorkspaceFact(path="calculator.py", exists=True)},
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.UNKNOWN
    assert result.evaluations[0].status == CriterionStatus.UNKNOWN


def test_ts09_multiple_criteria_all_satisfied_fulfilled(evaluator):
    """TS-09: Multiple criteria all SATISFIED -> FULFILLED."""
    c1 = AcceptanceCriterion(criterion_id="c1", description="Ensure a.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    c2 = AcceptanceCriterion(criterion_id="c2", description="Ensure b.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Add files", user_request="Add files", criteria=(c1, c2))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={
            "a.txt": WorkspaceFact(path="a.txt", exists=True),
            "b.txt": WorkspaceFact(path="b.txt", exists=True),
        },
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.FULFILLED
    assert result.recommended_action == RecommendedAction.COMPLETE
    assert len(result.evaluations) == 2


def test_ts10_multiple_criteria_one_unsatisfied_partially_fulfilled(evaluator):
    """TS-10: Multiple criteria (1 SATISFIED, 1 UNSATISFIED) -> PARTIALLY_FULFILLED & REPLAN."""
    c1 = AcceptanceCriterion(criterion_id="c1", description="Ensure a.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    c2 = AcceptanceCriterion(criterion_id="c2", description="Ensure b.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Add files", user_request="Add files", criteria=(c1, c2))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={
            "a.txt": WorkspaceFact(path="a.txt", exists=True),
            "b.txt": WorkspaceFact(path="b.txt", exists=False),
        },
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.PARTIALLY_FULFILLED
    assert result.recommended_action == RecommendedAction.REPLAN
    assert "c2" in result.missing_requirements


def test_ts11_multiple_criteria_one_unknown_partially_fulfilled(evaluator):
    """TS-11: Multiple criteria (1 SATISFIED, 1 UNKNOWN) -> PARTIALLY_FULFILLED & WAIT_FOR_USER."""
    c1 = AcceptanceCriterion(criterion_id="c1", description="Ensure a.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    c2 = AcceptanceCriterion(criterion_id="c2", description="Refactor b.py", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Mixed", user_request="Mixed", criteria=(c1, c2))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={
            "a.txt": WorkspaceFact(path="a.txt", exists=True),
            "b.py": WorkspaceFact(path="b.py", exists=True),
        },
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.PARTIALLY_FULFILLED
    assert result.recommended_action == RecommendedAction.WAIT_FOR_USER
    assert "c2" in result.missing_requirements


def test_ts12_contradictory_evidence_unknown(evaluator):
    """TS-12: Contradictory evidence (Verification fact SATISFIED vs Workspace fact UNSATISFIED) -> UNKNOWN."""
    c1 = AcceptanceCriterion(criterion_id="c1", description="Remove legacy cache.tmp", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Remove", user_request="Remove", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"cache.tmp": WorkspaceFact(path="cache.tmp", exists=True)},  # File exists -> UNSATISFIED
        verification_facts={"c1": {"passed": True, "details": "Verified removed"}},    # Verification says True -> SATISFIED
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.UNKNOWN
    assert result.evaluations[0].status == CriterionStatus.UNKNOWN
    assert "Contradictory evidence" in result.evaluations[0].rationale


def test_ts13_duplicate_evidence_deterministic(evaluator):
    """TS-13: Evaluating identical goal & evidence bundle produces identical result."""
    c1 = AcceptanceCriterion(criterion_id="c1", description="Ensure a.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Add a", user_request="Add a", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"a.txt": WorkspaceFact(path="a.txt", exists=True)},
    )

    res1 = evaluator.evaluate(goal, evidence)
    res2 = evaluator.evaluate(goal, evidence)

    assert res1.status == res2.status
    assert res1.missing_requirements == res2.missing_requirements
    assert res1.evaluations == res2.evaluations


def test_ts14_criteria_reordering_deterministic(evaluator):
    """TS-14: Reordering criteria tuple [c1, c2] vs [c2, c1] preserves deterministic goal evaluation."""
    c1 = AcceptanceCriterion(criterion_id="c1", description="Ensure a.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    c2 = AcceptanceCriterion(criterion_id="c2", description="Ensure b.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)

    goal1 = Goal(statement="Add files", user_request="Add files", criteria=(c1, c2))
    goal2 = Goal(statement="Add files", user_request="Add files", criteria=(c2, c1))

    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={
            "a.txt": WorkspaceFact(path="a.txt", exists=True),
            "b.txt": WorkspaceFact(path="b.txt", exists=True),
        },
    )

    res1 = evaluator.evaluate(goal1, evidence)
    res2 = evaluator.evaluate(goal2, evidence)

    assert res1.status == res2.status == GoalStatus.FULFILLED


def test_ts15_status_change_preserves_goal_hash(evaluator):
    """TS-15: Updating Goal.status from PENDING to FULFILLED does NOT change Goal.goal_hash."""
    c1 = AcceptanceCriterion(criterion_id="c1", description="Ensure a.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal_pending = Goal(statement="Add a", user_request="Add a", criteria=(c1,), status=GoalStatus.PENDING)
    goal_fulfilled = goal_pending.with_status(GoalStatus.FULFILLED)

    assert goal_pending.goal_hash == goal_fulfilled.goal_hash


def test_ts16_goal_drift_changes_goal_hash():
    """TS-16: Modifying user_request or criteria description alters Goal.goal_hash."""
    g1 = Goal.construct(user_request="Objective A")
    g2 = Goal.construct(user_request="Objective B")

    assert g1.goal_hash != g2.goal_hash


def test_negative_invariant_no_criteria_creation(evaluator):
    """Negative Invariant: Evaluator does NOT create or invent criteria."""
    goal = Goal(statement="Goal", user_request="Req", criteria=())
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z")

    res = evaluator.evaluate(goal, evidence)

    assert len(goal.criteria) == 0
    assert len(res.evaluations) == 0


def test_negative_invariant_no_goal_mutation(evaluator):
    """Negative Invariant: Evaluator does NOT mutate Goal object."""
    c1 = AcceptanceCriterion(criterion_id="c1", description="Ensure a.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Add a", user_request="Add a", criteria=(c1,), status=GoalStatus.PENDING)
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z")

    evaluator.evaluate(goal, evidence)

    assert goal.status == GoalStatus.PENDING
    assert len(goal.criteria) == 1


def test_negative_invariant_no_plan_step_verification_mix(evaluator):
    """Negative Invariant: Evaluator evaluates Goal criteria, NOT PlanStep verification_criteria strings."""
    c1 = AcceptanceCriterion(criterion_id="c1", description="Ensure a.txt exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Add a", user_request="Add a", criteria=(c1,))

    step = PlanStep(
        id="step_1",
        objective="Inspect a.txt",
        verification_criteria=["Step local verification criteria"],  # NOT a Goal AcceptanceCriterion!
    )
    plan = StructuredPlan.create(goal=goal.statement, steps=[step], metadata={"goal_domain": goal.to_dict(), "goal_hash": goal.goal_hash})

    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z")

    res = evaluator.evaluate(goal, evidence)

    assert len(res.evaluations) == 1
    assert res.evaluations[0].criterion_id == "c1"
    assert "Step local verification criteria" not in [e.criterion_id for e in res.evaluations]
