"""
Unit tests for A.2.1 — AuthorizedPlanScope and PlanValidator Authorization.
Verifies all safety invariants A through I specified in ADA 0.5-A.2.1.
"""

from dataclasses import FrozenInstanceError
import pytest

from ada.domain.intent import ExecutionIntent, IntentMode
from ada.domain.plan import AuthorizedPlanScope, StructuredPlan, PlanStep, PlanState
from ada.planning.validator import PlanValidator, PlanValidationError


def test_invariant_a_tool_outside_intent_rejected():
    """Invariant A: A plan using a tool outside ExecutionIntent allowed_tools must be rejected."""
    intent = ExecutionIntent.analysis_only(target_paths=("src/",))
    plan = StructuredPlan.create(
        goal="Test mutating tool in read-only intent",
        intent_id=intent.intent_id,
        steps=[
            PlanStep(
                id="step_1",
                objective="Write a file",
                allowed_tools=["write_file"],
                affected_paths=["src/main.py"],
                verification_criteria=["File exists"],
            )
        ],
    )
    validator = PlanValidator()
    with pytest.raises(PlanValidationError) as exc_info:
        validator.authorize(plan, intent=intent)
    assert "read-only ExecutionIntent" in str(exc_info.value) or "mutating tool" in str(exc_info.value)


def test_invariant_b_path_outside_intent_rejected():
    """Invariant B: A plan affecting a path outside ExecutionIntent target_paths must be rejected."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/allowed.py",))
    plan = StructuredPlan.create(
        goal="Touch restricted path",
        intent_id=intent.intent_id,
        steps=[
            PlanStep(
                id="step_1",
                objective="Modify restricted path",
                allowed_tools=["read_file"],
                affected_paths=["etc/passwd"],
                verification_criteria=["Check contents"],
            )
        ],
    )
    validator = PlanValidator()
    with pytest.raises(PlanValidationError) as exc_info:
        validator.authorize(plan, intent=intent)
    assert "outside ExecutionIntent target_paths" in str(exc_info.value)


def test_invariant_c_d_valid_plan_produces_subset_scope():
    """Invariants C & D: A valid plan produces AuthorizedPlanScope whose tools and paths are subsets of intent."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py", "tests/test_main.py"))
    plan = StructuredPlan.create(
        goal="Valid code inspection",
        intent_id=intent.intent_id,
        steps=[
            PlanStep(
                id="step_1",
                objective="Read main.py",
                allowed_tools=["read_file"],
                affected_paths=["src/main.py"],
                verification_criteria=["Read ok"],
            ),
            PlanStep(
                id="step_2",
                objective="Read tests",
                dependencies=["step_1"],
                allowed_tools=["read_file", "list_dir"],
                affected_paths=["tests/test_main.py"],
                verification_criteria=["List ok"],
            ),
        ],
    )
    validator = PlanValidator()
    scope = validator.authorize(plan, intent=intent)

    assert isinstance(scope, AuthorizedPlanScope)
    assert scope.plan_id == plan.plan_id
    assert scope.intent_id == intent.intent_id
    assert scope.authorized_tools == frozenset(["read_file", "list_dir"])
    assert scope.authorized_paths == frozenset(["src/main.py", "tests/test_main.py"])
    assert scope.authorized_tools.issubset(frozenset(["read_file", "list_dir", "write_file", "execute_command"]))
    assert scope.authorized_paths.issubset(frozenset(intent.target_paths))


def test_invariant_e_scope_immutable():
    """Invariant E: AuthorizedPlanScope cannot be mutated after creation."""
    scope = AuthorizedPlanScope(
        plan_id="plan_123",
        intent_id="intent_456",
        authorized_tools=frozenset(["read_file"]),
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
        authorized_at="2026-09-21T00:00:00Z",
    )
    with pytest.raises(FrozenInstanceError):
        scope.plan_id = "plan_hacked"  # type: ignore

    with pytest.raises(FrozenInstanceError):
        scope.authorized_tools = frozenset(["sh"])  # type: ignore


def test_invariant_f_scope_cannot_broaden_intent():
    """Invariant F: Scope cannot broaden ExecutionIntent limits."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/app.py",))
    plan = StructuredPlan.create(
        goal="Attempt broadening path",
        intent_id=intent.intent_id,
        steps=[
            PlanStep(
                id="step_1",
                objective="Access root",
                allowed_tools=["read_file"],
                affected_paths=["/root/secret"],
                verification_criteria=["Check file"],
            )
        ],
    )
    validator = PlanValidator()
    with pytest.raises(PlanValidationError):
        validator.authorize(plan, intent=intent)


def test_invariant_g_step_limit_enforced():
    """Invariant G: Authorized step limit cannot exceed maximum allowed steps."""
    intent = ExecutionIntent.direct_execution()
    plan = StructuredPlan.create(
        goal="Too many steps plan",
        intent_id=intent.intent_id,
        steps=[
            PlanStep(
                id=f"step_{i}",
                objective=f"Objective {i}",
                dependencies=[f"step_{i-1}"] if i > 1 else [],
                allowed_tools=["read_file"],
                affected_paths=[],
                verification_criteria=["Check step"],
            )
            for i in range(1, 15)  # 14 steps > max_steps 10
        ],
    )
    validator = PlanValidator(max_steps=10)
    with pytest.raises(PlanValidationError) as exc_info:
        validator.authorize(plan, intent=intent)
    assert "exceeds maximum allowed steps" in str(exc_info.value)


def test_invariant_h_no_authorization_token():
    """Invariant H: AuthorizedPlanScope has no authorization_token field."""
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        authorized_tools=frozenset(["read_file"]),
        authorized_paths=frozenset(["src/"]),
        max_steps_authorized=5,
        authorized_at="2026-09-21T00:00:00Z",
    )
    assert not hasattr(scope, "authorization_token")
    assert "authorization_token" not in scope.to_dict()


def test_invariant_i_no_invalid_authorization_fallback():
    """Invariant I: Invalid plan authorization throws exception and produces no scope fallback."""
    intent = ExecutionIntent.direct_execution()
    invalid_plan = StructuredPlan.create(
        goal="",  # Empty goal -> invalid
        intent_id=intent.intent_id,
        steps=[
            PlanStep(
                id="step_1",
                objective="Read file",
                allowed_tools=["read_file"],
                affected_paths=[],
                verification_criteria=["OK"],
            )
        ],
    )
    validator = PlanValidator()
    with pytest.raises(PlanValidationError):
        validator.authorize(invalid_plan, intent=intent)


# ==============================================================================
# A.2.3-B.1.2 CANONICAL INTENT <-> STRUCTURED PLAN IDENTITY TESTS
# ==============================================================================

def test_test_a_missing_identity():
    """Test A (A.2.3-B.1.2): Missing plan.intent_id fails closed during authorization."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py",), intent_id="I1")
    plan = StructuredPlan.create(
        goal="Missing identity plan",
        intent_id="",  # Empty intent_id!
        steps=[
            PlanStep(
                id="s1",
                objective="Inspect file",
                allowed_tools=["read_files"],
                affected_paths=["src/main.py"],
                verification_criteria=["Inspected"],
            )
        ],
    )
    validator = PlanValidator()
    with pytest.raises(PlanValidationError) as exc_info:
        validator.authorize(plan, intent=intent)
    assert "without intent_id" in str(exc_info.value)
    assert plan.intent_id == ""  # Proves validator did NOT mutate plan.intent_id


def test_test_b_mismatched_identity():
    """Test B (A.2.3-B.1.2): Mismatched plan.intent_id and intent.intent_id is rejected fail closed."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py",), intent_id="I2")
    plan = StructuredPlan.create(
        goal="Mismatched plan",
        intent_id="I1",  # Mismatched!
        steps=[
            PlanStep(
                id="s1",
                objective="Inspect file",
                allowed_tools=["read_files"],
                affected_paths=["src/main.py"],
                verification_criteria=["Inspected"],
            )
        ],
    )
    validator = PlanValidator()
    with pytest.raises(PlanValidationError) as exc_info:
        validator.authorize(plan, intent=intent)
    assert "does not match ExecutionIntent intent_id" in str(exc_info.value)
    assert plan.intent_id == "I1"  # Proves validator did NOT mutate plan.intent_id


def test_test_c_matching_identity():
    """Test C (A.2.3-B.1.2): Matching plan.intent_id and intent.intent_id succeeds."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py",), intent_id="I1")
    plan = StructuredPlan.create(
        goal="Matching identity plan",
        intent_id="I1",
        steps=[
            PlanStep(
                id="s1",
                objective="Inspect file",
                allowed_tools=["read_files"],
                affected_paths=["src/main.py"],
                verification_criteria=["Inspected"],
            )
        ],
    )
    validator = PlanValidator()
    scope = validator.authorize(plan, intent=intent)
    assert scope is not None
    assert scope.intent_id == "I1"
    assert scope.plan_id == plan.plan_id


def test_test_d_validator_does_not_mutate_identity():
    """Test D (A.2.3-B.1.2): PlanValidator does NOT silently mutate plan.intent_id when authorizing."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py",), intent_id="I1")
    plan = StructuredPlan.create(
        goal="Unbound plan",
        intent_id="",  # Empty!
        steps=[
            PlanStep(
                id="s1",
                objective="Inspect file",
                allowed_tools=["read_files"],
                affected_paths=["src/main.py"],
                verification_criteria=["Inspected"],
            )
        ],
    )
    validator = PlanValidator()
    with pytest.raises(PlanValidationError):
        validator.authorize(plan, intent=intent)

    # Verification: plan.intent_id MUST remain empty string ""
    assert plan.intent_id == ""


def test_no_intent_provided_fails_closed():
    """Test (A.2.3-B.1.2): Attempting to authorize plan without any ExecutionIntent fails closed."""
    plan = StructuredPlan.create(
        goal="No intent plan",
        intent_id="I1",
        steps=[
            PlanStep(
                id="s1",
                objective="Inspect file",
                allowed_tools=["read_files"],
                affected_paths=["src/main.py"],
                verification_criteria=["Inspected"],
            )
        ],
    )
    validator = PlanValidator()
    with pytest.raises(PlanValidationError) as exc_info:
        validator.authorize(plan, intent=None)
    assert "without a governing ExecutionIntent" in str(exc_info.value)


def test_serialization_preserves_intent_id():
    """Test: to_dict() and from_dict() preserve intent_id string key."""
    plan = StructuredPlan.create(
        goal="Serialization goal",
        steps=[
            PlanStep(
                id="s1",
                objective="Obj",
                allowed_tools=["read_files"],
                affected_paths=["src/main.py"],
                verification_criteria=["Criteria"],
            )
        ],
        intent_id="intent_serde_456",
    )
    d = plan.to_dict()
    assert d["intent_id"] == "intent_serde_456"

    restored = StructuredPlan.from_dict(d)
    assert restored.intent_id == "intent_serde_456"
    assert restored.plan_id == plan.plan_id


def test_replanning_preserves_intent_id():
    """Test: replan() propagates original intent_id to revision N+1."""
    from ada.planning.planner import StructuredPlanner
    from unittest.mock import MagicMock

    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py",), intent_id="intent_replan_789")
    mock_model = MagicMock()
    mock_model.complete.return_value = MagicMock(
        text='{"goal": "Goal", "steps": [{"id": "step_2", "objective": "New obj", "dependencies": [], "allowed_tools": ["read_files"], "affected_paths": ["src/main.py"], "verification_criteria": ["Done"]}]}'
    )
    planner = StructuredPlanner(model_or_llm_client=mock_model)

    from ada.domain.goal import Goal
    g_auth = Goal.construct("Goal")
    initial_plan = StructuredPlan.create(
        goal="Goal",
        steps=[
            PlanStep(
                id="step_1",
                objective="Obj 1",
                allowed_tools=["read_files"],
                affected_paths=["src/main.py"],
                verification_criteria=["Done"],
            )
        ],
        intent_id="intent_replan_789",
        execution_intent=intent,
        metadata={"goal_domain": g_auth.to_dict(), "goal_hash": g_auth.goal_hash},
    )

    failed_step = initial_plan.steps[0]

    revised_plan = planner.replan(
        previous_plan=initial_plan,
        failed_step=failed_step,
        evidence="Step 1 failed verification",
        reason="Verification failure",
    )

    assert revised_plan.revision == 1
    assert revised_plan.intent_id == "intent_replan_789"

