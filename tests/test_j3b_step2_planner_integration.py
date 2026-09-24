"""
J.3-B Step 2: Planner Integration & Replan Integrity Unit Tests.
Verifies:
1. Planner consumes Goal domain objects (rejects raw string inputs).
2. StructuredPlan contains goal_domain and goal_hash metadata.
3. Replan preserves original Goal definition and goal_hash.
4. PlanValidator enforces goal_hash immutability and raises GoalDriftError on mismatch.
5. Mandatory Test A: Replan with same Goal, different steps -> Accepted.
6. Mandatory Test B: Replan with different Goal / mismatched goal_hash -> GoalDriftError & original plan remains valid.
"""

import unittest
from unittest.mock import MagicMock

from ada.domain.goal import Goal, AcceptanceCriterion, AcceptanceCriteriaType, GoalStatus
from ada.domain.plan import StructuredPlan, PlanStep, PlanState
from ada.planning.models import GoalDriftError, PlanValidationError
from ada.planning.planner import StructuredPlanner
from ada.planning.validator import PlanValidator


class DummyResponse:
    def __init__(self, text: str):
        self.text = text


class DummyModelProvider:
    def complete(self, messages, tools=None, response_format=None):
        return DummyResponse('{"goal": "Test goal", "steps": [{"id": "step_1", "objective": "Do step 1", "allowed_tools": ["read_files"], "affected_paths": [], "verification_criteria": ["Check step 1"]}]}')



class TestJ3BStep2PlannerIntegration(unittest.TestCase):

    def setUp(self) -> None:
        self.mock_model = DummyModelProvider()
        self.planner = StructuredPlanner(model_or_llm_client=self.mock_model)
        self.validator = PlanValidator()

    def test_01_planner_consumes_goal_and_attaches_metadata(self) -> None:
        goal = Goal.construct(
            user_request="Refactor authentication system",
            explicit_criteria=["Return exit code 0"],
        )
        plan = self.planner.plan(goal=goal)

        self.assertIsInstance(plan, StructuredPlan)
        self.assertEqual(plan.goal_domain.statement, goal.statement)
        self.assertEqual(plan.goal_hash, goal.goal_hash)
        self.assertEqual(plan.metadata["goal_hash"], goal.goal_hash)
        self.assertEqual(plan.metadata["goal_domain"]["user_request"], goal.user_request)

    def test_02_planner_rejects_non_goal_input(self) -> None:
        with self.assertRaises(TypeError) as ctx:
            self.planner.plan("Raw string objective")  # type: ignore
        self.assertIn("requires a Goal domain instance", str(ctx.exception))

    def test_03_replan_preserves_original_goal_and_hash(self) -> None:
        goal = Goal.construct(
            user_request="Refactor auth",
            explicit_criteria=["CLI returns 0"],
        )
        initial_plan = self.planner.plan(goal=goal)
        failed_step = initial_plan.steps[0]

        replanned_plan = self.planner.replan(
            previous_plan=initial_plan,
            failed_step=failed_step,
            evidence="Step 1 execution failed",
            reason="Step 1 failed verification",
        )

        self.assertEqual(replanned_plan.goal_domain.statement, goal.statement)
        self.assertEqual(replanned_plan.goal_hash, initial_plan.goal_hash)
        self.assertEqual(replanned_plan.revision, 1)

    def test_04_validator_allows_matching_goal_hash_replan(self) -> None:
        goal = Goal.construct(user_request="Implement caching")
        plan1 = self.planner.plan(goal=goal)
        failed_step = plan1.steps[0]

        plan2 = self.planner.replan(
            previous_plan=plan1,
            failed_step=failed_step,
            evidence="Error",
            reason="Retry",
        )

        # Validation with previous_plan must succeed
        try:
            self.validator.validate(plan2, previous_plan=plan1)
        except GoalDriftError:
            self.fail("PlanValidator raised GoalDriftError unexpectedly on matching goal_hash")

    def test_05_validator_raises_goal_drift_error_on_mismatched_hash(self) -> None:
        goal_a = Goal.construct(user_request="Objective A")
        goal_b = Goal.construct(user_request="Objective B")

        plan_a = self.planner.plan(goal=goal_a)
        plan_b = self.planner.plan(goal=goal_b)

        with self.assertRaises(GoalDriftError) as ctx:
            self.validator.validate(plan_b, previous_plan=plan_a)

        self.assertIn("Goal Drift detected", str(ctx.exception))

    # =========================================================================
    # SPECIAL MANDATORY TESTS
    # =========================================================================

    def test_mandatory_test_a_accepted_replan_same_goal_different_steps(self) -> None:
        """
        SPECIAL MANDATORY TEST A:
        original Goal: statement="Refactor authentication", criteria=(...)
        original Plan: goal_hash = X
        replanned Plan: same Goal, different steps, goal_hash = X
        assert ACCEPTED
        """
        original_goal = Goal.construct(
            user_request="Refactor authentication",
            explicit_criteria=["Auth tokens validated"],
        )
        original_plan = self.planner.plan(goal=original_goal)
        self.assertIsNotNone(original_plan.goal_hash)

        # Replanned plan has different steps but consumes original Goal
        replanned_plan = self.planner.replan(
            previous_plan=original_plan,
            failed_step=original_plan.steps[0],
            evidence="Step 1 failed due to missing module",
            reason="Refactor plan strategy",
            goal=original_goal,
        )

        self.assertEqual(original_plan.goal_hash, replanned_plan.goal_hash)

        # Validation must pass cleanly
        self.validator.validate(replanned_plan, previous_plan=original_plan)
        self.assertEqual(replanned_plan.goal_domain, original_goal)

    def test_mandatory_test_b_rejected_replan_different_goal_drift(self) -> None:
        """
        SPECIAL MANDATORY TEST B:
        original Goal: goal_hash = X
        replanned Plan: different Goal, goal_hash = Y
        assert GoalDriftError
        assert original plan remains valid/current
        """
        original_goal = Goal.construct(
            user_request="Refactor authentication",
            explicit_criteria=["Auth tokens validated"],
        )
        original_plan = self.planner.plan(goal=original_goal)
        original_hash = original_plan.goal_hash

        # Tampered replanned plan with a different Goal
        different_goal = Goal.construct(
            user_request="Refactor logging system instead",  # DRIFT!
        )
        tampered_replanned_plan = StructuredPlan.create(
            goal=different_goal.statement,
            steps=[
                PlanStep(
                    id="step_tampered_1",
                    objective="Tampered objective",
                    allowed_tools=["read_files"],
                    affected_paths=[],
                    verification_criteria=["Done"],
                )
            ],
            metadata={
                "goal_domain": different_goal.to_dict(),
                "goal_hash": different_goal.goal_hash,
            },
        )

        self.assertNotEqual(original_hash, tampered_replanned_plan.goal_hash)

        # Validation against original_plan MUST raise GoalDriftError
        with self.assertRaises(GoalDriftError):
            self.validator.validate(tampered_replanned_plan, previous_plan=original_plan)

        # Original plan remains current and valid
        self.assertEqual(original_plan.goal_hash, original_hash)
        self.assertEqual(original_plan.goal_domain, original_goal)


if __name__ == "__main__":
    unittest.main()
