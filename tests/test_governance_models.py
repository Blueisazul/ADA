"""
Unit tests for ADA 0.4 Phase 8.5-A Governance Models and States.
Covers:
1. TaskStatus.WAITING_FOR_APPROVAL and TaskStatus.SKIPPED
2. PlanState.WAITING_FOR_APPROVAL
3. PlanStepState.WAITING_FOR_APPROVAL and PlanStepState.VERIFYING
4. Serialization / deserialization roundtrips (Task, PlanStep, StructuredPlan, ExecutionIntent)
5. Task.from_plan_step() with SKIPPED, WAITING_FOR_APPROVAL, and VERIFYING
6. ExecutionIntent defaults, immutability, factory methods, and validation
"""

import unittest
from ada.domain.task import Task, TaskPriority, TaskStatus
from ada.domain.task_tree import TaskTree
from ada.domain.session import SessionState
from ada.planning.models import PlanState, PlanStepState, PlanStep, StructuredPlan
from ada.planning.policy import ExecutionIntent, IntentMode


class TestGovernanceModelsAndStates(unittest.TestCase):
    """Test suite verifying Phase 8.5-A governance domain models and states."""

    def test_1_task_status_new_enums_and_from_str(self):
        """Verify TaskStatus WAITING_FOR_APPROVAL and SKIPPED exist and from_str works."""
        self.assertEqual(TaskStatus.WAITING_FOR_APPROVAL.value, "WAITING_FOR_APPROVAL")
        self.assertEqual(TaskStatus.SKIPPED.value, "SKIPPED")

        self.assertEqual(TaskStatus.from_str("WAITING_FOR_APPROVAL"), TaskStatus.WAITING_FOR_APPROVAL)
        self.assertEqual(TaskStatus.from_str("waiting_for_approval"), TaskStatus.WAITING_FOR_APPROVAL)
        self.assertEqual(TaskStatus.from_str("SKIPPED"), TaskStatus.SKIPPED)
        self.assertEqual(TaskStatus.from_str("skipped"), TaskStatus.SKIPPED)

    def test_2_task_status_preserves_baseline_transitions_in_8_5_a(self):
        """Verify baseline _VALID_TRANSITIONS behavior is preserved in 8.5-A (no premature runtime changes)."""
        task = Task.create(project_id="proj_gov", title="Standard Task")
        self.assertEqual(task.status, TaskStatus.PENDING)

        # Baseline transition works: PENDING -> READY -> RUNNING -> COMPLETED
        task.set_status(TaskStatus.READY)
        self.assertEqual(task.status, TaskStatus.READY)
        task.set_status(TaskStatus.RUNNING)
        self.assertEqual(task.status, TaskStatus.RUNNING)
        task.set_status(TaskStatus.COMPLETED)
        self.assertEqual(task.status, TaskStatus.COMPLETED)

        # Direct instantiation with new governance states works without set_status
        task_approval = Task(
            task_id="task_appr",
            project_id="proj_gov",
            title="Direct Approval Task",
            status=TaskStatus.WAITING_FOR_APPROVAL,
        )
        self.assertEqual(task_approval.status, TaskStatus.WAITING_FOR_APPROVAL)

        task_skipped = Task(
            task_id="task_skip",
            project_id="proj_gov",
            title="Direct Skipped Task",
            status=TaskStatus.SKIPPED,
        )
        self.assertEqual(task_skipped.status, TaskStatus.SKIPPED)

        # Dynamic transitions to WAITING_FOR_APPROVAL/SKIPPED via set_status are blocked until execution phases
        pending_task = Task.create(project_id="proj_gov", title="Pending Task")
        with self.assertRaises(ValueError):
            pending_task.set_status(TaskStatus.WAITING_FOR_APPROVAL)
        with self.assertRaises(ValueError):
            pending_task.set_status(TaskStatus.SKIPPED)

    def test_3_plan_state_waiting_for_approval(self):
        """Verify PlanState.WAITING_FOR_APPROVAL exists and roundtrips in StructuredPlan."""
        self.assertEqual(PlanState.WAITING_FOR_APPROVAL.value, "WAITING_FOR_APPROVAL")
        plan = StructuredPlan.create(goal="Goal awaiting approval", steps=[])
        plan.state = PlanState.WAITING_FOR_APPROVAL
        self.assertEqual(plan.state, PlanState.WAITING_FOR_APPROVAL)

        serialized = plan.to_dict()
        self.assertEqual(serialized["state"], "WAITING_FOR_APPROVAL")

        deserialized = StructuredPlan.from_dict(serialized)
        self.assertEqual(deserialized.state, PlanState.WAITING_FOR_APPROVAL)

    def test_4_plan_step_state_waiting_for_approval_and_verifying(self):
        """Verify PlanStepState WAITING_FOR_APPROVAL and VERIFYING exist and roundtrip."""
        self.assertEqual(PlanStepState.WAITING_FOR_APPROVAL.value, "WAITING_FOR_APPROVAL")
        self.assertEqual(PlanStepState.VERIFYING.value, "VERIFYING")

        step1 = PlanStep(
            id="step_1",
            objective="Inspect code",
            status=PlanStepState.WAITING_FOR_APPROVAL,
        )
        step2 = PlanStep(
            id="step_2",
            objective="Verify change",
            status=PlanStepState.VERIFYING,
        )

        dict1 = step1.to_dict()
        self.assertEqual(dict1["status"], "WAITING_FOR_APPROVAL")
        res1 = PlanStep.from_dict(dict1)
        self.assertEqual(res1.status, PlanStepState.WAITING_FOR_APPROVAL)

        dict2 = step2.to_dict()
        self.assertEqual(dict2["status"], "VERIFYING")
        res2 = PlanStep.from_dict(dict2)
        self.assertEqual(res2.status, PlanStepState.VERIFYING)

    def test_5_task_serialization_with_new_statuses(self):
        """Verify Task to_dict and from_dict support WAITING_FOR_APPROVAL and SKIPPED."""
        task_approval = Task(
            task_id="task_appr_5",
            project_id="proj_gov",
            title="Awaiting user action",
            description="Needs human OK",
            status=TaskStatus.WAITING_FOR_APPROVAL,
        )

        data = task_approval.to_dict()
        self.assertEqual(data["status"], "WAITING_FOR_APPROVAL")

        restored = Task.from_dict(data)
        self.assertEqual(restored.status, TaskStatus.WAITING_FOR_APPROVAL)
        self.assertEqual(restored.title, "Awaiting user action")

        task_skipped = Task(
            task_id="task_skip_5",
            project_id="proj_gov",
            title="Skipped task",
            status=TaskStatus.SKIPPED,
        )
        data_skipped = task_skipped.to_dict()
        self.assertEqual(data_skipped["status"], "SKIPPED")

        restored_skipped = Task.from_dict(data_skipped)
        self.assertEqual(restored_skipped.status, TaskStatus.SKIPPED)

    def test_6_task_from_plan_step_compatibility(self):
        """Verify Task.from_plan_step() maps SKIPPED and WAITING_FOR_APPROVAL, and has defensive VERIFYING mapping."""
        # 1. PlanStep with SKIPPED -> Task with TaskStatus.SKIPPED
        step_skipped = PlanStep(
            id="step_skip",
            objective="Skipped step",
            status=PlanStepState.SKIPPED,
        )
        task_skipped = Task.from_plan_step(step_skipped, project_id="proj_1")
        self.assertEqual(task_skipped.status, TaskStatus.SKIPPED)
        self.assertEqual(task_skipped.id, "step_skip")

        # 2. PlanStep with WAITING_FOR_APPROVAL -> Task with TaskStatus.WAITING_FOR_APPROVAL
        step_approval = PlanStep(
            id="step_appr",
            objective="Approval step",
            status=PlanStepState.WAITING_FOR_APPROVAL,
        )
        task_approval = Task.from_plan_step(step_approval, project_id="proj_1")
        self.assertEqual(task_approval.status, TaskStatus.WAITING_FOR_APPROVAL)

        # 3. Defensive compatibility mapping: PlanStepState.VERIFYING -> TaskStatus.RUNNING.
        # This is strictly a defensive domain compatibility bridge (NOT a conceptual equivalence).
        step_verifying = PlanStep(
            id="step_ver",
            objective="Verifying step",
            status=PlanStepState.VERIFYING,
        )
        task_verifying = Task.from_plan_step(step_verifying, project_id="proj_1")
        self.assertEqual(task_verifying.status, TaskStatus.RUNNING)

    def test_7_structured_plan_to_task_tree_with_governance_states(self):
        """Verify StructuredPlan.to_task_tree() works seamlessly with new states."""
        step_1 = PlanStep(id="step_1", objective="Inspect", status=PlanStepState.COMPLETED)
        step_2 = PlanStep(id="step_2", objective="Ask user", status=PlanStepState.WAITING_FOR_APPROVAL)
        step_3 = PlanStep(id="step_3", objective="Skip this", status=PlanStepState.SKIPPED)

        plan = StructuredPlan.create(goal="Governance Tree Goal", steps=[step_1, step_2, step_3])
        tree = plan.to_task_tree(project_id="proj_tree")

        self.assertIsInstance(tree, TaskTree)
        self.assertEqual(len(tree.tasks), 3)
        self.assertEqual(tree.get_task("step_1").status, TaskStatus.COMPLETED)
        self.assertEqual(tree.get_task("step_2").status, TaskStatus.WAITING_FOR_APPROVAL)
        self.assertEqual(tree.get_task("step_3").status, TaskStatus.SKIPPED)

    def test_8_session_state_persistence_with_governance_task_tree(self):
        """Verify SessionState serializes and deserializes TaskTree with governance states."""
        step = PlanStep(id="step_g", objective="Gov step", status=PlanStepState.WAITING_FOR_APPROVAL)
        plan = StructuredPlan.create(goal="Session Gov Goal", steps=[step])
        tree = plan.to_task_tree(project_id="session_proj")

        session_state = SessionState(session_id="sess_gov_1", active_mode="CODE")
        session_state.set_task_tree(tree)

        dict_repr = session_state.to_dict()
        self.assertIsNotNone(dict_repr["task_tree"])

        restored_session = SessionState.from_dict(dict_repr)
        self.assertIsNotNone(restored_session.task_tree)
        self.assertEqual(restored_session.task_tree.get_task("step_g").status, TaskStatus.WAITING_FOR_APPROVAL)

    def test_9_execution_intent_defaults_and_immutability(self):
        """Verify ExecutionIntent is immutable and factory methods set appropriate defaults."""
        analysis = ExecutionIntent.analysis_only(target_paths=("calculator.py",))
        self.assertEqual(analysis.mode, IntentMode.ANALYSIS_ONLY)
        self.assertTrue(analysis.read_only)
        self.assertFalse(analysis.mutation_allowed)
        self.assertFalse(analysis.approval_required)
        self.assertFalse(analysis.test_allowed)
        self.assertFalse(analysis.destructive_allowed)
        self.assertEqual(analysis.target_paths, ("calculator.py",))

        # Immutability check
        with self.assertRaises(Exception):
            analysis.read_only = False  # type: ignore

        propose = ExecutionIntent.propose_only()
        self.assertEqual(propose.mode, IntentMode.PROPOSE_ONLY)
        self.assertTrue(propose.read_only)
        self.assertFalse(propose.mutation_allowed)

        gated = ExecutionIntent.mutation_gated(target_paths=("app.py",), test_allowed=True)
        self.assertEqual(gated.mode, IntentMode.MUTATION_GATED)
        self.assertFalse(gated.read_only)
        self.assertTrue(gated.mutation_allowed)
        self.assertTrue(gated.approval_required)
        self.assertTrue(gated.test_allowed)

        direct = ExecutionIntent.direct_execution()
        self.assertEqual(direct.mode, IntentMode.DIRECT_EXECUTION)
        self.assertFalse(direct.read_only)
        self.assertTrue(direct.mutation_allowed)
        self.assertFalse(direct.approval_required)

    def test_10_execution_intent_serialization_roundtrip(self):
        """Verify ExecutionIntent to_dict and from_dict roundtrip."""
        intent = ExecutionIntent.mutation_gated(
            target_paths=("calculator.py", "test_calculator.py"),
            test_allowed=True,
            source="user_explicit_prompt",
        )
        data = intent.to_dict()
        self.assertEqual(data["mode"], "MUTATION_GATED")
        self.assertEqual(data["mutation_allowed"], True)
        self.assertEqual(data["approval_required"], True)
        self.assertEqual(data["target_paths"], ["calculator.py", "test_calculator.py"])
        self.assertEqual(data["source"], "user_explicit_prompt")

        restored = ExecutionIntent.from_dict(data)
        self.assertEqual(restored, intent)
        self.assertEqual(restored.mode, IntentMode.MUTATION_GATED)
        self.assertEqual(restored.target_paths, ("calculator.py", "test_calculator.py"))


if __name__ == "__main__":
    unittest.main()
