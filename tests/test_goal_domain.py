"""
Unit tests for ADA Phase J.1 & J.2 Goal Domain Contract.
Verifies Goal, AcceptanceCriterion, GoalStatus, CriterionStatus, AcceptanceCriteriaType,
CriterionEvaluation, RecommendedAction, and GoalEvaluationResult.
"""

import pytest
from dataclasses import FrozenInstanceError

from ada.domain.goal import (
    Goal,
    GoalStatus,
    AcceptanceCriterion,
    AcceptanceCriteriaType,
    CriterionStatus,
    CriterionEvaluation,
    RecommendedAction,
    GoalEvaluationResult,
)


def test_acceptance_criterion_creation_and_defaults():
    crit = AcceptanceCriterion(
        description="Must fail-closed when auth token is missing",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    assert crit.criterion_id.startswith("crit_")
    assert crit.description == "Must fail-closed when auth token is missing"
    assert crit.criteria_type == AcceptanceCriteriaType.EXPLICIT


def test_acceptance_criterion_immutability():
    crit = AcceptanceCriterion(
        description="Verify syntax",
        criteria_type=AcceptanceCriteriaType.TECHNICAL,
    )
    with pytest.raises((FrozenInstanceError, AttributeError)):
        crit.description = "New description"


def test_acceptance_criterion_invalid_description():
    with pytest.raises(ValueError, match="description must be a non-empty string"):
        AcceptanceCriterion(description="", criteria_type=AcceptanceCriteriaType.EXPLICIT)

    with pytest.raises(ValueError, match="description must be a non-empty string"):
        AcceptanceCriterion(description="   ", criteria_type=AcceptanceCriteriaType.EXPLICIT)


def test_acceptance_criterion_serialization_roundtrip():
    crit1 = AcceptanceCriterion(
        criterion_id="crit_12345678",
        description="Check user authentication",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    crit_dict = crit1.to_dict()

    assert crit_dict == {
        "criterion_id": "crit_12345678",
        "description": "Check user authentication",
        "criteria_type": "EXPLICIT",
    }

    crit2 = AcceptanceCriterion.from_dict(crit_dict)
    assert crit2 == crit1


def test_criterion_evaluation_creation_and_serialization():
    ce = CriterionEvaluation(
        criterion_id="crit_12345678",
        status=CriterionStatus.SATISFIED,
        evidence_ids=("verification:crit_12345678",),
        rationale="Passed all tests",
    )
    assert ce.criterion_id == "crit_12345678"
    assert ce.status == CriterionStatus.SATISFIED
    assert ce.evidence_ids == ("verification:crit_12345678",)
    assert ce.rationale == "Passed all tests"

    ce_dict = ce.to_dict()
    assert ce_dict["status"] == "SATISFIED"
    assert ce_dict["evidence_ids"] == ["verification:crit_12345678"]

    ce_restored = CriterionEvaluation.from_dict(ce_dict)
    assert ce_restored == ce


def test_goal_evaluation_result_serialization_roundtrip():
    ce = CriterionEvaluation(
        criterion_id="crit_001",
        status=CriterionStatus.SATISFIED,
        evidence_ids=("verification:crit_001",),
        rationale="Criterion satisfied",
    )
    result = GoalEvaluationResult(
        goal_id="goal_999",
        status=GoalStatus.FULFILLED,
        evaluations=(ce,),
        missing_requirements=(),
        rationale="All criteria satisfied",
        evaluation_mode="DETERMINISTIC",
        recommended_action=RecommendedAction.COMPLETE,
        evaluated_at="2026-09-24T12:00:00Z",
    )

    res_dict = result.to_dict()
    assert res_dict["goal_id"] == "goal_999"
    assert res_dict["status"] == "FULFILLED"
    assert res_dict["recommended_action"] == "COMPLETE"
    assert len(res_dict["evaluations"]) == 1

    restored = GoalEvaluationResult.from_dict(res_dict)
    assert restored == result


def test_goal_creation_and_filtering():
    c_explicit = AcceptanceCriterion(
        description="Add fail-closed auth refactoring",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    c_derived = AcceptanceCriterion(
        description="Update docstrings for auth module",
        criteria_type=AcceptanceCriteriaType.DERIVED,
    )
    c_technical = AcceptanceCriterion(
        description="Python AST syntax check passed",
        criteria_type=AcceptanceCriteriaType.TECHNICAL,
    )

    goal = Goal(
        statement="Refactor authentication system",
        user_request="Please refactor auth to be fail-closed and add tests",
        criteria=(c_explicit, c_derived, c_technical),
    )

    assert goal.goal_id.startswith("goal_")
    assert goal.statement == "Refactor authentication system"
    assert goal.user_request == "Please refactor auth to be fail-closed and add tests"
    assert goal.status == GoalStatus.PENDING
    assert len(goal.criteria) == 3

    # Filtered properties
    assert goal.explicit_criteria == (c_explicit,)
    assert goal.derived_criteria == (c_derived,)
    assert goal.technical_criteria == (c_technical,)


def test_goal_immutability():
    goal = Goal(
        statement="Implement caching",
        user_request="Add redis caching layer",
    )
    with pytest.raises((FrozenInstanceError, AttributeError)):
        goal.status = GoalStatus.FULFILLED


def test_goal_with_status_and_criteria_transitions():
    c1 = AcceptanceCriterion(
        description="Check cache hit ratio",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal1 = Goal(
        statement="Cache integration",
        user_request="Integrate cache",
        criteria=(c1,),
        status=GoalStatus.PENDING,
    )

    c2 = AcceptanceCriterion(
        description="Verify docstrings",
        criteria_type=AcceptanceCriteriaType.DERIVED,
    )
    goal2 = goal1.with_criteria((c1, c2)).with_status(GoalStatus.FULFILLED)

    # Immutable verification
    assert goal1.status == GoalStatus.PENDING
    assert len(goal1.criteria) == 1

    assert goal2.goal_id == goal1.goal_id
    assert goal2.status == GoalStatus.FULFILLED
    assert len(goal2.criteria) == 2


def test_goal_invalid_data_validation():
    with pytest.raises(ValueError, match="statement must be a non-empty string"):
        Goal(statement="", user_request="Valid request")

    with pytest.raises(ValueError, match="user_request must be a non-empty string"):
        Goal(statement="Valid statement", user_request="")


def test_goal_serialization_roundtrip():
    crit = AcceptanceCriterion(
        criterion_id="crit_abc12345",
        description="Verify endpoint status code 200",
        criteria_type=AcceptanceCriteriaType.TECHNICAL,
    )
    goal1 = Goal(
        goal_id="goal_xyz98765",
        statement="API Status Check",
        user_request="Check API health endpoint",
        criteria=(crit,),
        status=GoalStatus.FULFILLED,
    )

    goal_dict = goal1.to_dict()
    assert goal_dict["goal_id"] == "goal_xyz98765"
    assert goal_dict["statement"] == "API Status Check"
    assert goal_dict["status"] == "FULFILLED"
    assert len(goal_dict["criteria"]) == 1

    goal2 = Goal.from_dict(goal_dict)
    assert goal2 == goal1


def test_invariants_status_and_type_distinctness():
    # Invariant 1: UNKNOWN != UNSATISFIED
    assert CriterionStatus.UNKNOWN != CriterionStatus.UNSATISFIED
    assert CriterionStatus.UNKNOWN.value != CriterionStatus.UNSATISFIED.value

    # Invariant 2: DERIVED != EXPLICIT
    assert AcceptanceCriteriaType.DERIVED != AcceptanceCriteriaType.EXPLICIT
    assert AcceptanceCriteriaType.DERIVED.value != AcceptanceCriteriaType.EXPLICIT.value

    # Invariant 3: Type check prevents silent elevation of DERIVED to EXPLICIT
    crit_derived = AcceptanceCriterion(
        description="Inferred log formatting",
        criteria_type=AcceptanceCriteriaType.DERIVED,
    )
    crit_explicit = AcceptanceCriterion(
        description="User requested log formatting",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )

    assert crit_derived.criteria_type != crit_explicit.criteria_type
    assert not (crit_derived.criteria_type == AcceptanceCriteriaType.EXPLICIT)


# =====================================================================
# J.3-B STEP 1: CANONICAL GOAL DOMAIN CORE TESTS
# =====================================================================

from ada.domain.plan import StructuredPlan, PlanStep


def test_j3b_step1_goal_construct_valid():
    goal = Goal.construct(
        user_request="Refactor authentication system",
        statement="Refactor auth system",
        explicit_criteria=["CLI auth command returns 0", "Fail closed on missing token"],
    )
    assert isinstance(goal, Goal)
    assert goal.goal_id.startswith("goal_")
    assert goal.status == GoalStatus.PENDING
    assert len(goal.criteria) == 2
    assert goal.criteria[0].criteria_type == AcceptanceCriteriaType.EXPLICIT
    assert goal.criteria[0].description == "CLI auth command returns 0"
    assert goal.criteria[1].description == "Fail closed on missing token"


def test_j3b_step1_goal_construct_preserves_user_request():
    raw_req = "   Update documentation for   the REST API   "
    goal = Goal.construct(user_request=raw_req)
    assert goal.user_request == "Update documentation for   the REST API"
    assert goal.statement == "Update documentation for   the REST API"


def test_j3b_step1_goal_construct_empty_criteria():
    goal1 = Goal.construct(user_request="Refactor logger")
    assert goal1.criteria == ()

    goal2 = Goal.construct(user_request="Refactor logger", explicit_criteria=[])
    assert goal2.criteria == ()


def test_j3b_step1_goal_hash_structural_equivalence():
    crit1 = AcceptanceCriterion(
        criterion_id="crit_001",
        description="Verify syntax",
        criteria_type=AcceptanceCriteriaType.TECHNICAL,
    )
    goal1 = Goal(
        goal_id="goal_111",
        statement="Refactor module",
        user_request="Refactor module request",
        criteria=(crit1,),
    )
    goal2 = Goal(
        goal_id="goal_222",  # Different goal_id container
        statement="Refactor module",
        user_request="Refactor module request",
        criteria=(crit1,),
    )
    assert goal1.goal_hash == goal2.goal_hash
    assert goal1.goal_hash.startswith("ghash_")


def test_j3b_step1_goal_hash_changes_on_structural_modification():
    goal1 = Goal.construct(user_request="Fix bug in calculator")
    goal2 = Goal.construct(user_request="Fix bug in calculator!")
    assert goal1.goal_hash != goal2.goal_hash

    goal3 = Goal.construct(user_request="Fix bug in calculator", statement="Statement modified")
    assert goal1.goal_hash != goal3.goal_hash

    goal4 = Goal.construct(user_request="Fix bug in calculator", explicit_criteria=["Must pass tests"])
    assert goal1.goal_hash != goal4.goal_hash


def test_j3b_step1_goal_hash_status_invariance():
    goal_pending = Goal.construct(
        user_request="Add feature X",
        explicit_criteria=["Feature X passes unit test"],
    )
    goal_fulfilled = goal_pending.with_status(GoalStatus.FULFILLED)
    goal_unfulfilled = goal_pending.with_status(GoalStatus.UNFULFILLED)

    assert goal_pending.status != goal_fulfilled.status
    assert goal_pending.goal_hash == goal_fulfilled.goal_hash
    assert goal_pending.goal_hash == goal_unfulfilled.goal_hash


def test_j3b_step1_structured_plan_goal_domain_property():
    goal = Goal.construct(
        user_request="Implement caching",
        explicit_criteria=["Redis cache integrated"],
    )
    plan = StructuredPlan.create(
        goal=goal.statement,
        steps=[],
        metadata={"goal_domain": goal.to_dict()},
    )
    reconstructed_goal = plan.goal_domain
    assert reconstructed_goal is not None
    assert reconstructed_goal.statement == goal.statement
    assert reconstructed_goal.user_request == goal.user_request
    assert reconstructed_goal.goal_hash == goal.goal_hash


def test_j3b_step1_structured_plan_goal_hash_property():
    goal = Goal.construct(user_request="Run lint checks")
    plan1 = StructuredPlan.create(
        goal=goal.statement,
        steps=[],
        metadata={"goal_domain": goal.to_dict(), "goal_hash": goal.goal_hash},
    )
    assert plan1.goal_hash == goal.goal_hash

    # Metadata fallback when only goal_hash string is stored
    plan2 = StructuredPlan.create(
        goal="Run lint checks",
        steps=[],
        metadata={"goal_hash": "ghash_1234567890abcdef"},
    )
    assert plan2.goal_hash == "ghash_1234567890abcdef"


def test_j3b_step1_goal_hash_criteria_order_determinism():
    crit_a = AcceptanceCriterion(criterion_id="crit_a", description="Alpha", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    crit_b = AcceptanceCriterion(criterion_id="crit_b", description="Beta", criteria_type=AcceptanceCriteriaType.EXPLICIT)

    goal_order1 = Goal(statement="Task", user_request="Task", criteria=(crit_a, crit_b))
    goal_order2 = Goal(statement="Task", user_request="Task", criteria=(crit_b, crit_a))

    assert goal_order1.goal_hash == goal_order2.goal_hash


def test_j3b_step1_serialization_roundtrip_preserves_hash():
    goal1 = Goal.construct(
        user_request="Verify DB migration",
        explicit_criteria=["Tables created successfully"],
    )
    goal_dict = goal1.to_dict()
    goal2 = Goal.from_dict(goal_dict)

    assert goal2 == goal1
    assert goal2.goal_hash == goal1.goal_hash
