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
from ada.checkpoint.manager import CheckpointManager
from ada.events.stream import EventStream
from ada.verification.engine import (
    VerificationEngine,
    VerificationSpec,
    VerificationResult,
    VerificationStatus,
    FileExistsCheck,
    FileModifiedCheck,
    PythonSyntaxCheck,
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
        (self.workspace / "readme.txt").write_text("workspace ok", encoding="utf-8")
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

        specs = {
            "step_1": VerificationSpec([FileExistsCheck("readme.txt")]),
            "step_2": VerificationSpec([FileExistsCheck("readme.txt")]),
        }
        res = orchestrator.run_planned_task("Valid task", verification_specs=specs)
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


class ActionAgentLoop:
    def __init__(self, action: Optional[Any] = None) -> None:
        self.action = action
        self.executed_objectives: List[str] = []
        self.verification = None
        self._active_state = None
        self.dispatcher = None

    def run(self, user_message: str, state: Any = None) -> str:
        self.executed_objectives.append(user_message)
        if self.action:
            self.action(user_message)
        return f"Agent response for: {user_message}"


class TestDeterministicStepVerification(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()

        self.registry = ToolRegistry()
        for name in ["read_files", "list_files", "search", "apply_patch", "run_tests", "shell", "git"]:
            self.registry.register(DummyTool(name))
        self.validator = PlanValidator(self.workspace, tool_registry=self.registry)

        self.event_stream = EventStream()
        self.checkpoint_manager = CheckpointManager(self.workspace, event_stream=self.event_stream)
        self.verifier = VerificationEngine(self.workspace)
        self.agent_loop = ActionAgentLoop()

        self.dummy_provider = DummyProvider()
        self.adapter = ProviderLLMClientAdapter(self.dummy_provider)
        self.planner = QwenPlanner(self.adapter, self.workspace)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _create_orchestrator(self, max_plan_revisions: int = 3) -> PlanDrivenOrchestrator:
        return PlanDrivenOrchestrator(
            planner=self.planner,
            agent_loop=self.agent_loop,
            verification_engine=self.verifier,
            validator=self.validator,
            workspace=self.workspace,
            max_plan_revisions=max_plan_revisions,
            event_stream=self.event_stream,
            checkpoint_manager=self.checkpoint_manager,
        )

    def test_1_existing_file_modified_verification_pass(self) -> None:
        """1. Archivo existente modificado -> FileModifiedCheck PASS."""
        target_file = self.workspace / "existing.txt"
        target_file.write_text("initial content", encoding="utf-8")

        def mutate_file(obj: str) -> None:
            target_file.write_text("modified content", encoding="utf-8")

        self.agent_loop.action = mutate_file

        step = PlanStep(
            id="step_1",
            objective="Modify existing.txt",
            allowed_tools=["apply_patch"],
            affected_paths=["existing.txt"],
            verification_criteria=["existing.txt modified"],
        )
        plan = StructuredPlan.create(goal="Modify task", steps=[step])
        self.planner.plan = MagicMock(return_value=plan)

        orchestrator = self._create_orchestrator()
        res = orchestrator.run_planned_task("Modify task")

        self.assertTrue(res.success)
        self.assertEqual(res.status, PlanState.COMPLETED)
        v_res = res.step_results["step_1"].verification_result
        self.assertIsNotNone(v_res)
        self.assertTrue(v_res.passed)
        mod_check = next(c for c in v_res.checks if c.name.startswith("File Modified"))
        self.assertTrue(mod_check.passed)

    def test_2_existing_file_unmodified_verification_fail(self) -> None:
        """2. Archivo existente sin modificar -> FileModifiedCheck FAIL."""
        target_file = self.workspace / "existing.txt"
        target_file.write_text("initial content", encoding="utf-8")

        self.agent_loop.action = None

        step = PlanStep(
            id="step_1",
            objective="Modify existing.txt",
            allowed_tools=["apply_patch"],
            affected_paths=["existing.txt"],
            verification_criteria=["existing.txt modified"],
        )
        plan = StructuredPlan.create(goal="Modify task", steps=[step])
        self.planner.plan = MagicMock(return_value=plan)

        orchestrator = self._create_orchestrator(max_plan_revisions=0)
        res = orchestrator.run_planned_task("Modify task")

        self.assertFalse(res.success)
        self.assertEqual(res.status, PlanState.FAILED)
        v_res = res.step_results["step_1"].verification_result
        self.assertIsNotNone(v_res)
        self.assertFalse(v_res.passed)
        mod_check = next(c for c in v_res.checks if c.name.startswith("File Modified"))
        self.assertFalse(mod_check.passed)
        self.assertIn("was not modified", mod_check.details)

    def test_3_new_file_created_verification_pass(self) -> None:
        """3. Archivo nuevo creado -> FileModifiedCheck PASS."""
        target_file = self.workspace / "new_file.txt"
        self.assertFalse(target_file.exists())

        def create_file(obj: str) -> None:
            target_file.write_text("brand new content", encoding="utf-8")

        self.agent_loop.action = create_file

        step = PlanStep(
            id="step_1",
            objective="Create new_file.txt",
            allowed_tools=["apply_patch"],
            affected_paths=["new_file.txt"],
            verification_criteria=["new_file.txt created"],
        )
        plan = StructuredPlan.create(goal="Create task", steps=[step])
        self.planner.plan = MagicMock(return_value=plan)

        orchestrator = self._create_orchestrator()
        res = orchestrator.run_planned_task("Create task")

        self.assertTrue(res.success)
        self.assertEqual(res.status, PlanState.COMPLETED)
        v_res = res.step_results["step_1"].verification_result
        self.assertIsNotNone(v_res)
        self.assertTrue(v_res.passed)
        mod_check = next(c for c in v_res.checks if c.name.startswith("File Modified"))
        self.assertTrue(mod_check.passed)
        self.assertIn("was created", mod_check.details)

    def test_4_python_modified_valid_syntax_verification_pass(self) -> None:
        """4. Python modificado con sintaxis válida -> PASS (FileModifiedCheck + PythonSyntaxCheck)."""
        target_file = self.workspace / "script.py"
        target_file.write_text("x = 1\n", encoding="utf-8")

        def mutate_py(obj: str) -> None:
            target_file.write_text("x = 2\ndef hello():\n    return 'world'\n", encoding="utf-8")

        self.agent_loop.action = mutate_py

        step = PlanStep(
            id="step_1",
            objective="Update script.py",
            allowed_tools=["apply_patch"],
            affected_paths=["script.py"],
            verification_criteria=["script.py updated"],
        )
        plan = StructuredPlan.create(goal="Py task", steps=[step])
        self.planner.plan = MagicMock(return_value=plan)

        orchestrator = self._create_orchestrator()
        res = orchestrator.run_planned_task("Py task")

        self.assertTrue(res.success)
        self.assertEqual(res.status, PlanState.COMPLETED)
        v_res = res.step_results["step_1"].verification_result
        self.assertIsNotNone(v_res)
        self.assertTrue(v_res.passed)
        names = [c.name for c in v_res.checks]
        self.assertTrue(any(n.startswith("File Modified") for n in names))
        self.assertTrue(any(n.startswith("Python Syntax") for n in names))
        for c in v_res.checks:
            self.assertTrue(c.passed)

    def test_5_python_modified_syntax_error_verification_fail_and_rollback_replan(self) -> None:
        """5. Python modificado con SyntaxError -> FAIL + rollback/replan."""
        target_file = self.workspace / "script.py"
        initial_content = "def valid():\n    return True\n"
        target_file.write_text(initial_content, encoding="utf-8")

        def mutate_bad_syntax(obj: str) -> None:
            if self.checkpoint_manager and self.checkpoint_manager.active_checkpoint_id:
                self.checkpoint_manager.prepare_mutation(
                    self.checkpoint_manager.active_checkpoint_id,
                    "script.py",
                )
            target_file.write_text("def broken_syntax(:\n", encoding="utf-8")

        self.agent_loop.action = mutate_bad_syntax

        step = PlanStep(
            id="step_1",
            objective="Update script.py",
            allowed_tools=["apply_patch"],
            affected_paths=["script.py"],
            verification_criteria=["script.py updated"],
        )
        initial_plan = StructuredPlan.create(goal="Py task", steps=[step])
        revised_step = PlanStep(
            id="step_1_retry",
            objective="Fix syntax in script.py",
            allowed_tools=["apply_patch"],
            affected_paths=["script.py"],
            verification_criteria=["script.py fixed"],
        )
        revised_plan = StructuredPlan.create(goal="Py task", steps=[revised_step])

        self.planner.plan = MagicMock(return_value=initial_plan)
        self.planner.replan = MagicMock(return_value=revised_plan)

        orchestrator = self._create_orchestrator(max_plan_revisions=1)
        res = orchestrator.run_planned_task("Py task")

        self.assertTrue(self.planner.replan.called)
        replan_args = self.planner.replan.call_args[1]
        self.assertEqual(replan_args["failed_step"].id, "step_1")
        self.assertIn("SyntaxError", replan_args["evidence"])
        self.assertEqual(res.revisions_count, 1)

    def test_6_non_python_file_modified_pass_without_syntax_check(self) -> None:
        """6. Archivo no-Python modificado -> PASS sin PythonSyntaxCheck."""
        target_file = self.workspace / "data.json"
        target_file.write_text('{"count": 1}', encoding="utf-8")

        def mutate_json(obj: str) -> None:
            target_file.write_text('{"count": 2, "syntax_invalid_for_py": true}', encoding="utf-8")

        self.agent_loop.action = mutate_json

        step = PlanStep(
            id="step_1",
            objective="Update data.json",
            allowed_tools=["apply_patch"],
            affected_paths=["data.json"],
            verification_criteria=["data.json updated"],
        )
        plan = StructuredPlan.create(goal="JSON task", steps=[step])
        self.planner.plan = MagicMock(return_value=plan)

        orchestrator = self._create_orchestrator()
        res = orchestrator.run_planned_task("JSON task")

        self.assertTrue(res.success)
        v_res = res.step_results["step_1"].verification_result
        self.assertIsNotNone(v_res)
        self.assertTrue(v_res.passed)
        names = [c.name for c in v_res.checks]
        self.assertTrue(any(n.startswith("File Modified") for n in names))
        self.assertFalse(any(n.startswith("Python Syntax") for n in names))
        self.assertTrue(all(c.passed for c in v_res.checks))

    def test_7_explicit_verification_spec_preserves_override(self) -> None:
        """7. Explicit VerificationSpec mantiene override sin checks automáticos."""
        target_file = self.workspace / "unchanged.py"
        target_file.write_text("x = 1\n", encoding="utf-8")

        self.agent_loop.action = None

        step = PlanStep(
            id="step_1",
            objective="Read unchanged.py",
            allowed_tools=["read_files"],
            affected_paths=["unchanged.py"],
            verification_criteria=["unchanged.py exists"],
        )
        plan = StructuredPlan.create(goal="Read task", steps=[step])
        self.planner.plan = MagicMock(return_value=plan)

        explicit_spec = VerificationSpec([FileExistsCheck("unchanged.py")])
        specs = {"step_1": explicit_spec}

        orchestrator = self._create_orchestrator()
        res = orchestrator.run_planned_task("Read task", verification_specs=specs)

        self.assertTrue(res.success)
        v_res = res.step_results["step_1"].verification_result
        self.assertIsNotNone(v_res)
        self.assertTrue(v_res.passed)
        self.assertEqual(len(v_res.checks), 1)
        self.assertTrue(v_res.checks[0].name.startswith("File Exists"))
        self.assertFalse(any(c.name.startswith("File Modified") for c in v_res.checks))
        self.assertFalse(any(c.name.startswith("Python Syntax") for c in v_res.checks))

    def test_8_failure_when_no_tool_mutation_with_affected_paths(self) -> None:
        """8. Fallo cuando no hubo tool mutation pero el archivo estaba en affected_paths."""
        target_file = self.workspace / "calculator.py"
        target_file.write_text("def add(a, b): return a + b\n", encoding="utf-8")

        self.agent_loop.action = None

        step = PlanStep(
            id="step_1",
            objective="Add subtract to calculator.py",
            allowed_tools=["apply_patch"],
            affected_paths=["calculator.py"],
            verification_criteria=["calculator.py modified"],
        )
        plan = StructuredPlan.create(goal="Fake edit task", steps=[step])
        self.planner.plan = MagicMock(return_value=plan)

        orchestrator = self._create_orchestrator(max_plan_revisions=0)
        res = orchestrator.run_planned_task("Fake edit task")

        self.assertFalse(res.success)
        self.assertEqual(res.status, PlanState.FAILED)
        v_res = res.step_results["step_1"].verification_result
        self.assertIsNotNone(v_res)
        self.assertFalse(v_res.passed)
        mod_chk = next(c for c in v_res.checks if c.name.startswith("File Modified"))
        self.assertFalse(mod_chk.passed)
        self.assertIn("was not modified", mod_chk.details)

    def test_9_verification_failure_uses_existing_rollback(self) -> None:
        """9. Verification failure utiliza rollback existente de CheckpointManager."""
        target_file = self.workspace / "rollback_test.txt"
        initial_content = "pristine content\n"
        target_file.write_text(initial_content, encoding="utf-8")

        def mutate_with_checkpoint(obj: str) -> None:
            cp_id = self.checkpoint_manager.active_checkpoint_id
            self.checkpoint_manager.prepare_mutation(cp_id, "rollback_test.txt")
            target_file.write_text("corrupted content\n", encoding="utf-8")

        self.agent_loop.action = mutate_with_checkpoint

        step = PlanStep(
            id="step_1",
            objective="Mutate file",
            allowed_tools=["apply_patch"],
            affected_paths=["rollback_test.txt"],
            verification_criteria=["must pass"],
        )
        plan = StructuredPlan.create(goal="Rollback test", steps=[step])
        self.planner.plan = MagicMock(return_value=plan)

        failing_spec = VerificationSpec([FileExistsCheck("nonexistent_file.txt")])
        specs = {"step_1": failing_spec}

        orchestrator = self._create_orchestrator(max_plan_revisions=0)
        res = orchestrator.run_planned_task("Rollback test", verification_specs=specs)

        self.assertFalse(res.success)
        self.assertEqual(target_file.read_text(encoding="utf-8"), initial_content)

    def test_10_verification_failure_uses_existing_replan(self) -> None:
        """10. Verification failure utiliza replan existente con evidencia formateada."""
        target_file = self.workspace / "replan_test.txt"
        target_file.write_text("orig\n", encoding="utf-8")

        step = PlanStep(
            id="step_1",
            objective="Perform step",
            allowed_tools=["apply_patch"],
            affected_paths=["replan_test.txt"],
            verification_criteria=["replan_test.txt modified"],
        )
        plan = StructuredPlan.create(goal="Replan flow test", steps=[step])
        self.planner.plan = MagicMock(return_value=plan)

        revised_step = PlanStep(
            id="step_2",
            objective="Perform step retry",
            allowed_tools=["apply_patch"],
            affected_paths=["replan_test.txt"],
            verification_criteria=["replan_test.txt modified"],
        )
        revised_plan = StructuredPlan.create(goal="Replan flow test", steps=[revised_step])
        self.planner.replan = MagicMock(return_value=revised_plan)

        self.agent_loop.action = None

        orchestrator = self._create_orchestrator(max_plan_revisions=1)
        res = orchestrator.run_planned_task("Replan flow test")

        self.assertTrue(self.planner.replan.called)
        replan_kwargs = self.planner.replan.call_args[1]
        self.assertEqual(replan_kwargs["failed_step"].id, "step_1")
        self.assertIn("replan_test.txt", replan_kwargs["evidence"])
        self.assertIn("was not modified", replan_kwargs["evidence"])
        self.assertEqual(res.revisions_count, 1)


if __name__ == "__main__":
    unittest.main()
