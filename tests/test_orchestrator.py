import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

from ada.agent.loop import AgentLoop
from ada.models.base import ModelResponse, ToolCall
from ada.orchestrator import PlanDrivenOrchestrator, OrchestratorResult
from ada.planning.adapter import ProviderLLMClientAdapter
from ada.planning.models import (
    PlanState,
    PlanStepState,
    PlanStep,
    StructuredPlan,
    PlanValidationError,
)
from ada.planning.planner import QwenPlanner
from ada.planning.validator import PlanValidator
from ada.tools.base import BaseTool, ToolDefinition, ToolCategory, ToolRequest, ToolResult
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry


class DummyTool(BaseTool):
    def __init__(self, name: str) -> None:
        super().__init__(ToolDefinition(name=name, description=f"Dummy {name}", category=ToolCategory.READ_ONLY))

    def execute(self, request: ToolRequest, context: Any = None) -> ToolResult:
        return ToolResult(tool_name=self.name, success=True, output="ok")
from ada.verification.engine import (
    VerificationEngine,
    VerificationSpec,
    VerificationResult,
    VerificationStatus,
    FileExistsCheck,
    BaseVerificationCheck,
    VerificationCheckResult,
)


class DummyProvider:
    def __init__(self, text_response: str = "{}") -> None:
        self.text_response = text_response
        self.last_messages: List[Dict[str, Any]] = []

    def complete(self, messages: List[Dict[str, Any]], tools: Optional[List[Dict[str, Any]]] = None) -> ModelResponse:
        self.last_messages = messages
        return ModelResponse(text=self.text_response, tool_calls=[], finish_reason="stop")


class DummyAgentLoop:
    def __init__(self) -> None:
        self.executed_objectives: List[str] = []
        self.verification = None
        self._active_state = None

    def run(self, user_message: str, state: Any = None) -> str:
        self.executed_objectives.append(user_message)
        return f"Agent response for: {user_message}"


class TestProviderLLMClientAdapter(unittest.TestCase):
    def test_adapter_delegates_to_provider(self) -> None:
        provider = DummyProvider(text_response="Plan JSON output")
        adapter = ProviderLLMClientAdapter(provider)
        output = adapter.generate("Create plan prompt", system_prompt="System prompt")
        self.assertEqual(output, "Plan JSON output")
        self.assertEqual(len(provider.last_messages), 2)
        self.assertEqual(provider.last_messages[0]["role"], "system")
        self.assertEqual(provider.last_messages[1]["role"], "user")


class TestPlanDrivenOrchestrator(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()

        self.registry = ToolRegistry()
        for name in ["read_files", "list_files", "search", "apply_patch", "run_tests", "shell", "git"]:
            self.registry.register(DummyTool(name))
        self.validator = PlanValidator(self.workspace, tool_registry=self.registry)

        self.dummy_provider = DummyProvider()
        self.adapter = ProviderLLMClientAdapter(self.dummy_provider)
        self.planner = QwenPlanner(self.adapter, self.workspace)
        self.agent_loop = DummyAgentLoop()
        self.verifier = VerificationEngine()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_1_valid_plan_execution_success(self) -> None:
        step1 = PlanStep(id="step_1", objective="Inspect workspace", allowed_tools=["list_files"], verification_criteria=["V1"])
        step2 = PlanStep(id="step_2", objective="Read code", dependencies=["step_1"], allowed_tools=["read_files"], verification_criteria=["V2"])
        plan = StructuredPlan.create(goal="Valid task", steps=[step1, step2])

        self.planner.plan = MagicMock(return_value=plan)
        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
        )

        res = orchestrator.run_planned_task("Valid task")
        self.assertTrue(res.success)
        self.assertEqual(res.status, PlanState.COMPLETED)
        self.assertEqual(len(self.agent_loop.executed_objectives), 2)
        self.assertEqual(res.step_results["step_1"].status, PlanStepState.COMPLETED)
        self.assertEqual(res.step_results["step_2"].status, PlanStepState.COMPLETED)

    def test_2_invalid_plan_rejected_by_validator(self) -> None:
        # Invalid plan with self dependency
        step1 = PlanStep(id="step_1", objective="Bad step", dependencies=["step_1"], allowed_tools=["read_files"], verification_criteria=["V1"])
        plan = StructuredPlan.create(goal="Invalid task", steps=[step1])

        self.planner.plan = MagicMock(return_value=plan)
        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
        )

        with self.assertRaises(PlanValidationError):
            orchestrator.run_planned_task("Invalid task")
        self.assertEqual(len(self.agent_loop.executed_objectives), 0)

    def test_3_verification_failure_triggers_replan(self) -> None:
        step1 = PlanStep(id="step_1", objective="Initial step", allowed_tools=["read_files"], verification_criteria=["V1"])
        initial_plan = StructuredPlan.create(goal="Replan task", steps=[step1])

        revised_step = PlanStep(id="step_2", objective="Revised step", allowed_tools=["list_files"], verification_criteria=["V2"])
        revised_plan = StructuredPlan.create(goal="Replan task", steps=[revised_step])

        self.planner.plan = MagicMock(return_value=initial_plan)
        self.planner.replan = MagicMock(return_value=revised_plan)

        # Verification spec that fails initially (checks for missing file)
        failing_spec = VerificationSpec([FileExistsCheck("missing_file.py")])
        specs = {"step_1": failing_spec}

        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
            max_plan_revisions=1,
        )

        res = orchestrator.run_planned_task("Replan task", verification_specs=specs)
        self.assertTrue(self.planner.replan.called)
        self.assertEqual(res.revisions_count, 1)

    def test_4_repeated_verification_failure_exceeds_max_revisions(self) -> None:
        step1 = PlanStep(id="step_1", objective="Failing step", allowed_tools=["read_files"], verification_criteria=["V1"])
        initial_plan = StructuredPlan.create(goal="Failing task", steps=[step1])
        self.planner.plan = MagicMock(return_value=initial_plan)

        def mock_replan(previous_plan: Any, failed_step: Any, evidence: str, reason: str) -> StructuredPlan:
            new_step = PlanStep(id=f"step_replan_{previous_plan.revision + 1}", objective="Failing step", allowed_tools=["read_files"], verification_criteria=["V1"])
            rev = StructuredPlan.create(goal="Failing task", steps=[new_step])
            rev.revision = previous_plan.revision + 1
            return rev

        self.planner.replan = MagicMock(side_effect=mock_replan)

        failing_spec = VerificationSpec([FileExistsCheck("missing_file.py")])
        specs = {"step_1": failing_spec, "step_replan_1": failing_spec, "step_replan_2": failing_spec}

        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
            max_plan_revisions=2,
        )

        res = orchestrator.run_planned_task("Failing task", verification_specs=specs)
        self.assertFalse(res.success)
        self.assertEqual(res.status, PlanState.FAILED)
        self.assertEqual(res.revisions_count, 2)

    def test_5_completed_step_not_executed_again(self) -> None:
        step1 = PlanStep(id="step_1", objective="Step 1", allowed_tools=["list_files"], verification_criteria=["V1"])
        step2 = PlanStep(id="step_2", objective="Step 2", dependencies=["step_1"], allowed_tools=["read_files"], verification_criteria=["V2"])
        initial_plan = StructuredPlan.create(goal="Multi-step task", steps=[step1, step2])

        # Step 2 fails initially, trigger replan
        revised_step2 = PlanStep(id="step_2", objective="Step 2 revised", dependencies=["step_1"], allowed_tools=["read_files"], verification_criteria=["V2"])
        revised_plan = StructuredPlan.create(goal="Multi-step task", steps=[step1, revised_step2])

        self.planner.plan = MagicMock(return_value=initial_plan)
        self.planner.replan = MagicMock(return_value=revised_plan)

        failing_spec = VerificationSpec([FileExistsCheck("missing_file.py")])
        # step 2 fails on first plan, passes on revised plan
        call_count = 0
        def dynamic_verify(project: Any, task: Any, spec: Any) -> VerificationResult:
            nonlocal call_count
            call_count += 1
            if task.task_id == "step_2" and call_count == 2:
                return VerificationResult(task_id="step_2", passed=False, status=VerificationStatus.FAILED, summary="Failed", details="Missing file", checks=[])
            return VerificationResult(task_id=task.task_id, passed=True, status=VerificationStatus.PASSED, summary="Passed", details="OK", checks=[])

        self.verifier.verify = MagicMock(side_effect=dynamic_verify)

        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
            max_plan_revisions=2,
        )

        res = orchestrator.run_planned_task("Multi-step task")
        # step_1 objective should be executed ONLY ONCE
        step1_executions = [obj for obj in self.agent_loop.executed_objectives if obj == "Step 1"]
        self.assertEqual(len(step1_executions), 1)

    def test_6_failed_dependency_blocks_dependents(self) -> None:
        step1 = PlanStep(id="step_1", objective="Step 1", allowed_tools=["read_files"], verification_criteria=["V1"])
        step2 = PlanStep(id="step_2", objective="Step 2", dependencies=["step_1"], allowed_tools=["read_files"], verification_criteria=["V2"])
        plan = StructuredPlan.create(goal="Dep task", steps=[step1, step2])

        self.planner.plan = MagicMock(return_value=plan)
        failing_spec = VerificationSpec([FileExistsCheck("missing_file.py")])

        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
            max_plan_revisions=0,
        )

        res = orchestrator.run_planned_task("Dep task", verification_specs={"step_1": failing_spec})
        self.assertFalse(res.success)
        self.assertEqual(res.executed_plan.get_step("step_1").status, PlanStepState.FAILED)
        self.assertEqual(res.executed_plan.get_step("step_2").status, PlanStepState.BLOCKED)

    def test_7_evidence_formatting_contains_failed_checks(self) -> None:
        step1 = PlanStep(id="step_1", objective="Failing step", allowed_tools=["read_files"], verification_criteria=["V1"])
        plan = StructuredPlan.create(goal="Evidence task", steps=[step1])

        self.planner.plan = MagicMock(return_value=plan)
        self.planner.replan = MagicMock(return_value=plan)
        failing_spec = VerificationSpec([FileExistsCheck("missing_target_file.py")])

        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
            max_plan_revisions=1,
        )

        orchestrator.run_planned_task("Evidence task", verification_specs={"step_1": failing_spec})
        self.assertTrue(self.planner.replan.called)
        replan_kwargs = self.planner.replan.call_args[1]
        evidence = replan_kwargs["evidence"]
        self.assertIn("missing_target_file.py", evidence)

    def test_8_architecture_decoupling_isolation(self) -> None:
        orchestrator = PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
        )
        self.assertIsNone(getattr(self.agent_loop, "verification", None))
        self.assertFalse(hasattr(self.verifier, "agent_loop"))
        self.assertFalse(hasattr(self.planner, "dispatcher"))


if __name__ == "__main__":
    unittest.main()
