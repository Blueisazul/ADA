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
    # Create intent with allowed_tools attribute mock/dataclass extension
    intent = ExecutionIntent.analysis_only(target_paths=("src/",))
    # analysis_only is read_only=True, mutation_allowed=False
    plan = StructuredPlan.create(
        goal="Test mutating tool in read-only intent",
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
    plan = StructuredPlan.create(
        goal="Too many steps plan",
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
        validator.authorize(plan)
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
    invalid_plan = StructuredPlan.create(
        goal="",  # Empty goal -> invalid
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
        validator.authorize(invalid_plan)
